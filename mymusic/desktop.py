"""Десктоп-клиент MyMusic для Linux (Arch): локальный сервер, прокси и офлайн-режим.

Схема повторяет Android-приложение:

* интерфейс открывается в своём окне приложения (GTK + WebKitGTK),
  внутри — локальный адрес ``http://127.0.0.1:8766``;
* в онлайн-режиме запросы ``/api/*`` прозрачно уходят на сервер MyMusic,
  запущенный на другом компьютере;
* в офлайн-режиме те же самые эндпоинты отдаёт локальное хранилище
  скачанных треков — сервер и интернет не нужны;
* если сервер пропал, клиент сам переключается на скачанное.

Модуль использует только стандартную библиотеку Python.
"""
from __future__ import annotations

import errno
import html
import json
import mimetypes
import os
import random
import re
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from concurrent.futures import Future, ThreadPoolExecutor
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, unquote, urlparse
from urllib.request import Request, urlopen

from . import config, desktop_app

APP_NAME = "MyMusic"
APP_VERSION = "1.0"
DEFAULT_PORT = 8766
PROXY_TIMEOUT = 25

for _ext, _mime in {
    ".js": "text/javascript",
    ".svg": "image/svg+xml",
    ".mp3": "audio/mpeg",
    ".flac": "audio/flac",
    ".ogg": "audio/ogg",
    ".oga": "audio/ogg",
    ".opus": "audio/opus",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".wav": "audio/wav",
    ".mp4": "video/mp4",
    ".webm": "video/webm",
}.items():
    mimetypes.add_type(_mime, _ext)


# ---------------------------------------------------------------------------
# пути и настройки
# ---------------------------------------------------------------------------


def _xdg(env: str, default: Path) -> Path:
    value = os.environ.get(env)
    return Path(value).expanduser() if value else default


def config_dir() -> Path:
    return _xdg("XDG_CONFIG_HOME", Path.home() / ".config") / "mymusic"


def settings_path() -> Path:
    return config_dir() / "desktop.json"


def default_data_dir() -> Path:
    return _xdg("XDG_DATA_HOME", Path.home() / ".local" / "share") / "mymusic"


def cache_dir() -> Path:
    return _xdg("XDG_CACHE_HOME", Path.home() / ".cache") / "mymusic"


def load_settings() -> dict[str, Any]:
    data: dict[str, Any] = {}
    try:
        raw = json.loads(settings_path().read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            data = raw
    except (OSError, ValueError):
        data = {}
    return {
        "server": str(data.get("server") or "").strip(),
        "port": int(data.get("port") or DEFAULT_PORT),
    }


def save_settings(settings: dict[str, Any]) -> None:
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(settings, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, path)


def normalize_server(value: str) -> str:
    value = (value or "").strip()
    if not value:
        return ""
    if "://" not in value:
        value = "http://" + value
    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("Адрес должен выглядеть так: http://192.168.1.10:8765")
    return value.rstrip("/")


def human_bytes(value: int) -> str:
    size = float(max(0, int(value)))
    for unit in ("Б", "КБ", "МБ", "ГБ", "ТБ"):
        if size < 1024 or unit == "ТБ":
            return f"{size:.0f} {unit}" if unit == "Б" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} ТБ"


# ---------------------------------------------------------------------------
# локальное хранилище скачанного
# ---------------------------------------------------------------------------


def _safe_ext(ext: str) -> str:
    value = re.sub(r"[^a-z0-9]", "", (ext or "").lower())
    return value or "mp3"


def _safe_video_ext(ext: str) -> str:
    """Расширение видеофайла; по умолчанию mp4, а не аудио-расширение."""
    value = re.sub(r"[^a-z0-9]", "", (ext or "").lower())
    return value or "mp4"


class OfflineStore:
    """Метаданные и файлы скачанных треков.

    Имена файлов генерируются только из числового id, поэтому путь из
    метаданных не может выйти за пределы каталога хранилища.
    """

    TRACK_FIELDS = (
        "title", "artist", "album", "album_artist", "genre", "year",
        "track_no", "disc_no", "duration", "bpm", "energy", "danceability",
        "valence", "brightness", "loudness", "key_index", "key_mode", "key",
    )
    VIDEO_FIELDS = ("title", "channel", "source_url", "duration", "size", "thumbnail")

    def __init__(self, root: Path | None = None) -> None:
        self.root = Path(root).expanduser() if root else default_data_dir() / "offline"
        self.audio_dir = self.root / "audio"
        self.cover_dir = self.root / "covers"
        self.video_dir = self.root / "videos"
        self.meta_path = self.root / "offline.json"
        self.lock = threading.RLock()
        self.batching = False
        self.data: dict[str, Any] = {"version": 1, "tracks": {}, "videos": {}}
        self._load()

    # --- файлы --------------------------------------------------------
    def _load(self) -> None:
        try:
            raw = json.loads(self.meta_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and (
                isinstance(raw.get("tracks"), dict) or isinstance(raw.get("videos"), dict)
            ):
                self.data = raw
        except (OSError, ValueError):
            self.data = {"version": 1, "tracks": {}, "videos": {}}
        if not isinstance(self.data.get("tracks"), dict):
            self.data["tracks"] = {}
        if not isinstance(self.data.get("videos"), dict):
            self.data["videos"] = {}

        # Загрузка, прерванная закрытием приложения, не должна навсегда
        # остаться в состоянии «downloading» — ни для треков, ни для видео.
        changed = False
        for entries in (self.data["tracks"], self.data["videos"]):
            for entry in entries.values():
                if not isinstance(entry, dict):
                    continue
                if entry.get("status") in ("queued", "downloading"):
                    entry["status"] = "error"
                    entry["error"] = "Загрузка была прервана"
                    entry["progress"] = 0
                    changed = True
        if changed:
            self.save()

    def save(self) -> None:
        with self.lock:
            self._save_locked()

    def _save_locked(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        temp = self.meta_path.with_suffix(".json.tmp")
        temp.write_text(json.dumps(self.data, ensure_ascii=False), encoding="utf-8")
        os.replace(temp, self.meta_path)

    def _tracks_locked(self) -> dict[str, Any]:
        return self.data.setdefault("tracks", {})

    def entry(self, track_id: int) -> dict[str, Any] | None:
        with self.lock:
            entry = self._tracks_locked().get(str(int(track_id)))
            return dict(entry) if isinstance(entry, dict) else None

    def is_done(self, track_id: int) -> bool:
        entry = self.entry(track_id)
        return bool(entry and entry.get("status") == "done")

    def done_entries(self) -> list[dict[str, Any]]:
        with self.lock:
            result = [
                dict(entry)
                for entry in self._tracks_locked().values()
                if isinstance(entry, dict) and entry.get("status") == "done"
            ]
        result.sort(key=lambda item: float(item.get("added_at") or 0), reverse=True)
        return result

    def done_count(self) -> int:
        with self.lock:
            return sum(
                1 for entry in self._tracks_locked().values()
                if isinstance(entry, dict) and entry.get("status") == "done"
            )

    def begin_batch(self) -> None:
        with self.lock:
            self.batching = True

    def end_batch(self) -> None:
        with self.lock:
            self.batching = False
            self._save_locked()

    def begin(self, track: dict[str, Any], ext: str) -> bool:
        try:
            track_id = int(track.get("id") or 0)
        except (TypeError, ValueError):
            return False
        if track_id <= 0:
            return False
        now = time.time()
        with self.lock:
            tracks = self._tracks_locked()
            key = str(track_id)
            existing = tracks.get(key)
            if isinstance(existing, dict) and existing.get("status") == "done":
                return False
            entry: dict[str, Any] = {}
            for field in self.TRACK_FIELDS:
                if field in track:
                    entry[field] = track[field]
            entry.update({
                "id": track_id,
                "ext": _safe_ext(ext),
                "status": "queued",
                "progress": 0,
                "downloaded": 0,
                "total": int(track.get("file_size") or 0),
                "bytes": 0,
                "error": "",
                "mime": "",
                "cover_mime": "",
                "audio_file": "",
                "cover_file": "",
                "remote_audio": str(track.get("audio_url") or ""),
                "remote_cover": str(track.get("cover_url") or ""),
                "liked": bool(existing.get("liked", track.get("liked", False)))
                if isinstance(existing, dict) else bool(track.get("liked", False)),
                "disliked": bool(existing.get("disliked", False)) if isinstance(existing, dict) else False,
                "play_count": int(existing.get("play_count", 0)) if isinstance(existing, dict) else 0,
                "completed_plays": int(existing.get("completed_plays", 0)) if isinstance(existing, dict) else 0,
                "skip_count": int(existing.get("skip_count", 0)) if isinstance(existing, dict) else 0,
                "last_played": float(existing.get("last_played", 0)) if isinstance(existing, dict) else 0.0,
                "added_at": float(existing.get("added_at", 0)) if isinstance(existing, dict) else now,
            })
            tracks[key] = entry
            if not self.batching:
                self._save_locked()
            return True

    def mark_downloading(self, track_id: int) -> None:
        with self.lock:
            entry = self._tracks_locked().get(str(int(track_id)))
            if not isinstance(entry, dict):
                return
            entry["status"] = "downloading"
            entry["error"] = ""
            self._save_locked()

    def set_progress(self, track_id: int, downloaded: int, total: int) -> None:
        # Прогресс обновляется часто, поэтому не пишется на диск каждый раз.
        with self.lock:
            entry = self._tracks_locked().get(str(int(track_id)))
            if not isinstance(entry, dict):
                return
            entry["downloaded"] = max(0, int(downloaded))
            entry["total"] = max(0, int(total))
            entry["progress"] = (
                min(100, int(round(downloaded * 100.0 / total))) if total > 0 else -1
            )

    def complete(self, track_id: int, audio_file: str, cover_file: str,
                 size: int, mime: str, cover_mime: str) -> None:
        with self.lock:
            entry = self._tracks_locked().get(str(int(track_id)))
            if not isinstance(entry, dict):
                return
            entry.update({
                "status": "done",
                "progress": 100,
                "downloaded": int(size),
                "total": int(size),
                "bytes": int(size),
                "error": "",
                "audio_file": audio_file or "",
                "cover_file": cover_file or "",
                "mime": mime or "",
                "cover_mime": cover_mime or "",
                "finished_at": time.time(),
            })
            self._save_locked()

    def fail(self, track_id: int, message: str) -> None:
        with self.lock:
            entry = self._tracks_locked().get(str(int(track_id)))
            if not isinstance(entry, dict):
                return
            entry["status"] = "error"
            entry["error"] = message or "Не удалось скачать"
            entry["progress"] = 0
            self._save_locked()

    def remove(self, track_id: int) -> None:
        track_id = int(track_id)
        with self.lock:
            entry = self._tracks_locked().pop(str(track_id), None)
            self._save_locked()
        if isinstance(entry, dict):
            for path in (
                self.file_for(entry.get("audio_file"), self.audio_dir),
                self.file_for(entry.get("cover_file"), self.cover_dir),
            ):
                if path is not None:
                    path.unlink(missing_ok=True)
        for part in self.audio_dir.glob(f"{track_id}.*.part"):
            part.unlink(missing_ok=True)
        self.cover_part_path(track_id).unlink(missing_ok=True)

    def clear_all(self) -> None:
        with self.lock:
            self.data = {"version": 1, "tracks": {}, "videos": {}}
            self._save_locked()
        for directory in (self.audio_dir, self.cover_dir, self.video_dir):
            try:
                shutil.rmtree(directory)
            except OSError:
                pass

    def set_liked(self, track_id: int, liked: bool) -> None:
        with self.lock:
            entry = self._tracks_locked().get(str(int(track_id)))
            if not isinstance(entry, dict):
                return
            entry["liked"] = bool(liked)
            if liked:
                entry["disliked"] = False
            self._save_locked()

    def set_disliked(self, track_id: int, disliked: bool) -> None:
        with self.lock:
            entry = self._tracks_locked().get(str(int(track_id)))
            if not isinstance(entry, dict):
                return
            entry["disliked"] = bool(disliked)
            if disliked:
                entry["liked"] = False
            self._save_locked()

    def record_play(self, track_id: int) -> None:
        with self.lock:
            entry = self._tracks_locked().get(str(int(track_id)))
            if not isinstance(entry, dict):
                return
            entry["play_count"] = int(entry.get("play_count", 0)) + 1
            entry["last_played"] = time.time()
            self._save_locked()

    def finish_play(self, track_id: int, completed: bool) -> None:
        if not completed:
            return
        with self.lock:
            entry = self._tracks_locked().get(str(int(track_id)))
            if not isinstance(entry, dict):
                return
            entry["completed_plays"] = int(entry.get("completed_plays", 0)) + 1
            self._save_locked()

    def record_skip(self, track_id: int) -> None:
        with self.lock:
            entry = self._tracks_locked().get(str(int(track_id)))
            if not isinstance(entry, dict):
                return
            entry["skip_count"] = int(entry.get("skip_count", 0)) + 1
            self._save_locked()

    # --- пути ---------------------------------------------------------
    def audio_part_path(self, track_id: int, ext: str) -> Path:
        return self.audio_dir / f"{int(track_id)}.{_safe_ext(ext)}.part"

    def audio_target_path(self, track_id: int, ext: str) -> Path:
        return self.audio_dir / f"{int(track_id)}.{_safe_ext(ext)}"

    def cover_part_path(self, track_id: int) -> Path:
        return self.cover_dir / f"{int(track_id)}.jpg.part"

    def cover_target_path(self, track_id: int) -> Path:
        return self.cover_dir / f"{int(track_id)}.jpg"

    @staticmethod
    def file_for(name: Any, base: Path) -> Path | None:
        if not name or "/" in str(name) or "\\" in str(name):
            return None
        target = (base / str(name)).resolve()
        try:
            target.relative_to(base.resolve())
        except ValueError:
            return None
        return target

    def audio_path(self, track_id: int) -> Path | None:
        entry = self.entry(track_id)
        if not entry or entry.get("status") != "done":
            return None
        path = self.file_for(entry.get("audio_file"), self.audio_dir)
        return path if path and path.is_file() else None

    def cover_path(self, track_id: int) -> Path | None:
        entry = self.entry(track_id)
        if not entry:
            return None
        path = self.file_for(entry.get("cover_file"), self.cover_dir)
        return path if path and path.is_file() else None

    def cover_mime(self, track_id: int) -> str:
        entry = self.entry(track_id) or {}
        return str(entry.get("cover_mime") or "image/jpeg")

    def audio_mime(self, track_id: int) -> str:
        entry = self.entry(track_id) or {}
        mime = str(entry.get("mime") or "")
        if mime:
            return mime
        return mimetypes.guess_type(str(entry.get("audio_file") or ""))[0] or "application/octet-stream"

    # --- состояние для интерфейса ------------------------------------
    def status_payload(self) -> dict[str, Any]:
        with self.lock:
            tracks = self._tracks_locked()
            active: dict[str, Any] = {}
            done_ids: list[int] = []
            done = 0
            size = 0
            for key, entry in tracks.items():
                if not isinstance(entry, dict):
                    continue
                status = entry.get("status", "none")
                if status == "done":
                    done += 1
                    size += max(0, int(entry.get("bytes") or entry.get("downloaded") or 0))
                    try:
                        done_ids.append(int(key))
                    except (TypeError, ValueError):
                        pass
                    continue
                active[key] = {
                    "status": status,
                    "progress": int(entry.get("progress", 0) or 0),
                    "downloaded": int(entry.get("downloaded", 0) or 0),
                    "total": int(entry.get("total", 0) or 0),
                    "error": entry.get("error", ""),
                }
            videos, video_done, video_count = self._video_status_locked()
            return {
                "tracks": active,
                "done": done_ids,
                "count": done,
                "bytes": size,
                "videos": videos,
                "video_done": video_done,
                "video_count": video_count,
            }

    # --- видео ---------------------------------------------------------
    def _videos_locked(self) -> dict[str, Any]:
        return self.data.setdefault("videos", {})

    def _video_status_locked(self) -> tuple[dict[str, Any], list[int], int]:
        """Активные загрузки, id готовых видео и их число (как в Android)."""
        active: dict[str, Any] = {}
        done_ids: list[int] = []
        done = 0
        for key, entry in self._videos_locked().items():
            if not isinstance(entry, dict):
                continue
            if entry.get("status") == "done":
                done += 1
                try:
                    done_ids.append(int(key))
                except (TypeError, ValueError):
                    pass
                continue
            active[key] = {
                "status": entry.get("status", "none"),
                "progress": int(entry.get("progress", 0) or 0),
                "downloaded": int(entry.get("downloaded", 0) or 0),
                "total": int(entry.get("total", 0) or 0),
                "error": entry.get("error", ""),
            }
        return active, done_ids, done

    def video_entry(self, video_id: int) -> dict[str, Any] | None:
        with self.lock:
            entry = self._videos_locked().get(str(int(video_id)))
            return dict(entry) if isinstance(entry, dict) else None

    def done_videos(self) -> list[dict[str, Any]]:
        with self.lock:
            result = [
                dict(entry)
                for entry in self._videos_locked().values()
                if isinstance(entry, dict) and entry.get("status") == "done"
            ]
        result.sort(key=lambda item: float(item.get("added_at") or 0), reverse=True)
        return result

    def video_count(self) -> int:
        with self.lock:
            return sum(
                1 for entry in self._videos_locked().values()
                if isinstance(entry, dict) and entry.get("status") == "done"
            )

    def begin_video(self, video: dict[str, Any], ext: str) -> bool:
        try:
            video_id = int(video.get("id") or 0)
        except (TypeError, ValueError):
            return False
        if video_id <= 0:
            return False
        now = time.time()
        with self.lock:
            videos = self._videos_locked()
            key = str(video_id)
            existing = videos.get(key)
            if isinstance(existing, dict) and existing.get("status") == "done":
                return False
            entry: dict[str, Any] = {}
            for field in self.VIDEO_FIELDS:
                if field in video:
                    entry[field] = video[field]
            entry.setdefault("title", str(video.get("filename") or "Видео"))
            entry.setdefault("channel", "")
            entry.setdefault("source_url", str(video.get("download_url") or ""))
            entry.setdefault("thumbnail", str(video.get("thumbnail") or ""))
            try:
                entry["duration"] = float(video.get("duration") or 0)
                entry["size"] = int(video.get("size") or 0)
            except (TypeError, ValueError):
                entry["duration"] = 0.0
                entry["size"] = 0
            entry.update({
                "id": video_id,
                "ext": _safe_video_ext(ext),
                "status": "queued",
                "progress": 0,
                "downloaded": 0,
                "total": int(video.get("size") or 0),
                "bytes": 0,
                "error": "",
                "mime": "",
                "video_file": "",
                "remote_video": str(video.get("download_url") or ""),
                "play_count": int(existing.get("play_count", 0)) if isinstance(existing, dict) else 0,
                "last_played": float(existing.get("last_played", 0)) if isinstance(existing, dict) else 0.0,
                "added_at": float(existing.get("added_at", 0)) if isinstance(existing, dict) else now,
            })
            videos[key] = entry
            if not self.batching:
                self._save_locked()
            return True

    def mark_downloading_video(self, video_id: int) -> None:
        with self.lock:
            entry = self._videos_locked().get(str(int(video_id)))
            if not isinstance(entry, dict):
                return
            entry["status"] = "downloading"
            entry["error"] = ""
            self._save_locked()

    def set_progress_video(self, video_id: int, downloaded: int, total: int) -> None:
        with self.lock:
            entry = self._videos_locked().get(str(int(video_id)))
            if not isinstance(entry, dict):
                return
            entry["downloaded"] = max(0, int(downloaded))
            entry["total"] = max(0, int(total))
            entry["progress"] = (
                min(100, int(round(downloaded * 100.0 / total))) if total > 0 else -1
            )

    def complete_video(self, video_id: int, video_file: str, size: int, mime: str) -> None:
        with self.lock:
            entry = self._videos_locked().get(str(int(video_id)))
            if not isinstance(entry, dict):
                return
            entry.update({
                "status": "done",
                "progress": 100,
                "downloaded": int(size),
                "total": int(size),
                "bytes": int(size),
                "error": "",
                "video_file": video_file or "",
                "mime": mime or "video/mp4",
                "finished_at": time.time(),
            })
            self._save_locked()

    def fail_video(self, video_id: int, message: str) -> None:
        with self.lock:
            entry = self._videos_locked().get(str(int(video_id)))
            if not isinstance(entry, dict):
                return
            entry["status"] = "error"
            entry["error"] = message or "Не удалось скачать"
            entry["progress"] = 0
            self._save_locked()

    def remove_video(self, video_id: int) -> None:
        video_id = int(video_id)
        with self.lock:
            entry = self._videos_locked().pop(str(video_id), None)
            self._save_locked()
        if isinstance(entry, dict):
            path = self.file_for(entry.get("video_file"), self.video_dir)
            if path is not None:
                path.unlink(missing_ok=True)
        for part in self.video_dir.glob(f"{video_id}.*.part"):
            part.unlink(missing_ok=True)

    def record_video_play(self, video_id: int) -> None:
        with self.lock:
            entry = self._videos_locked().get(str(int(video_id)))
            if not isinstance(entry, dict):
                return
            entry["play_count"] = int(entry.get("play_count", 0)) + 1
            entry["last_played"] = time.time()
            self._save_locked()

    def video_part_path(self, video_id: int, ext: str) -> Path:
        return self.video_dir / f"{int(video_id)}.{_safe_video_ext(ext)}.part"

    def video_target_path(self, video_id: int, ext: str) -> Path:
        return self.video_dir / f"{int(video_id)}.{_safe_video_ext(ext)}"

    def video_path(self, video_id: int) -> Path | None:
        entry = self.video_entry(video_id)
        if not entry or entry.get("status") != "done":
            return None
        path = self.file_for(entry.get("video_file"), self.video_dir)
        return path if path and path.is_file() else None

    def video_mime(self, video_id: int) -> str:
        entry = self.video_entry(video_id) or {}
        mime = str(entry.get("mime") or "")
        if mime:
            return mime
        return mimetypes.guess_type(str(entry.get("video_file") or ""))[0] or "video/mp4"


# ---------------------------------------------------------------------------
# загрузка треков с сервера
# ---------------------------------------------------------------------------


class DownloadCancelled(Exception):
    pass


def _describe_error(exc: BaseException) -> str:
    if isinstance(exc, HTTPError):
        return f"Сервер вернул HTTP {exc.code}"
    if isinstance(exc, URLError):
        return f"Сервер недоступен: {exc.reason}"
    if isinstance(exc, TimeoutError):
        return "Сервер не ответил вовремя"
    text = str(exc).strip()
    return text or exc.__class__.__name__


def _unavailable_message(exc: BaseException) -> str:
    """Формулировка для ответа 502 без задвоенного «Сервер недоступен»."""
    text = _describe_error(exc)
    if text.startswith("Сервер недоступен"):
        return text
    return f"Сервер недоступен: {text}"


class Downloader:
    def __init__(self, store: OfflineStore, workers: int = 4,
                 cookie_provider=None) -> None:
        self.store = store
        self.lock = threading.RLock()
        # Ключи треков — int, ключи видео — "video:<id>": id не пересекаются.
        self.jobs: dict[int | str, Future[None]] = {}
        self.cancelled: set[int | str] = set()
        self.cookie_provider = cookie_provider or (lambda: "")
        self.pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="mymusic-dl")

    def download(self, track: dict[str, Any]) -> bool:
        return self._enqueue(track)

    def download_all(self, tracks: list[dict[str, Any]]) -> int:
        started = 0
        self.store.begin_batch()
        try:
            for track in tracks:
                if self._enqueue(track):
                    started += 1
        finally:
            self.store.end_batch()
        return started

    def download_video(self, video: dict[str, Any]) -> bool:
        return self._enqueue_video(video)

    def download_videos(self, videos: list[dict[str, Any]]) -> int:
        started = 0
        self.store.begin_batch()
        try:
            for video in videos:
                if self._enqueue_video(video):
                    started += 1
        finally:
            self.store.end_batch()
        return started

    def _enqueue_video(self, video: dict[str, Any]) -> bool:
        try:
            video_id = int(video.get("id") or 0)
        except (TypeError, ValueError):
            return False
        download_url = str(video.get("download_url") or "")
        if video_id <= 0 or not download_url:
            return False
        ext = str(video.get("ext") or "").strip()
        if not ext:
            ext = Path(urlparse(download_url).path).suffix.lower().lstrip(".")
        ext = _safe_video_ext(ext)
        job_key = f"video:{video_id}"
        with self.lock:
            if job_key in self.jobs:
                return False
            if not self.store.begin_video(video, ext):
                return False
            self.cancelled.discard(job_key)
            future = self.pool.submit(self._run_video, dict(video), video_id,
                                      download_url, ext)
            self.jobs[job_key] = future
        return True

    def _enqueue(self, track: dict[str, Any]) -> bool:
        try:
            track_id = int(track.get("id") or 0)
        except (TypeError, ValueError):
            return False
        audio_url = str(track.get("audio_url") or "")
        if track_id <= 0 or not audio_url:
            return False
        if self.store.is_done(track_id):
            return False
        ext = str(track.get("ext") or "").strip()
        if not ext:
            ext = Path(urlparse(audio_url).path).suffix.lower().lstrip(".")
        ext = _safe_ext(ext)

        with self.lock:
            if track_id in self.jobs:
                return False
            if not self.store.begin(track, ext):
                return False
            self.cancelled.discard(track_id)
            future = self.pool.submit(self._run, dict(track), track_id, audio_url, ext)
            self.jobs[track_id] = future
        return True

    def remove(self, track_id: int) -> None:
        track_id = int(track_id)
        with self.lock:
            future = self.jobs.pop(track_id, None)
            if future is not None:
                self.cancelled.add(track_id)
                future.cancel()
        self.store.remove(track_id)

    def remove_video(self, video_id: int) -> None:
        job_key = f"video:{int(video_id)}"
        with self.lock:
            future = self.jobs.pop(job_key, None)
            if future is not None:
                self.cancelled.add(job_key)
                future.cancel()
        self.store.remove_video(video_id)

    def remove_all(self) -> None:
        with self.lock:
            # Ключи int (треки) и "video:<id>" (видео) отменяются одинаково.
            for key, future in self.jobs.items():
                self.cancelled.add(key)
                future.cancel()
            self.jobs.clear()
        self.store.clear_all()

    def shutdown(self) -> None:
        with self.lock:
            for key, future in self.jobs.items():
                self.cancelled.add(key)
                future.cancel()
            self.jobs.clear()
        self.pool.shutdown(wait=False, cancel_futures=True)

    def _is_cancelled(self, job_key: int | str) -> bool:
        with self.lock:
            return job_key in self.cancelled

    def _run(self, track: dict[str, Any], track_id: int, audio_url: str, ext: str) -> None:
        audio_part = self.store.audio_part_path(track_id, ext)
        audio_target = self.store.audio_target_path(track_id, ext)
        cover_target: Path | None = None
        cover_file = ""
        cover_mime = ""
        try:
            self.store.mark_downloading(track_id)
            hint = int(track.get("file_size") or 0)
            size, mime = self._fetch(audio_url, audio_part, track_id, True, hint,
                                     lambda: self._is_cancelled(track_id),
                                     self.store.set_progress)
            if self._is_cancelled(track_id):
                audio_part.unlink(missing_ok=True)
                return
            audio_target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(audio_part, audio_target)

            cover_url = str(track.get("cover_url") or "")
            if cover_url:
                cover_part = self.store.cover_part_path(track_id)
                cover_target = self.store.cover_target_path(track_id)
                try:
                    _, cover_mime = self._fetch(cover_url, cover_part, track_id, False, 0,
                                                lambda: self._is_cancelled(track_id),
                                                self.store.set_progress)
                    cover_target.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(cover_part, cover_target)
                    cover_file = cover_target.name
                    cover_target = cover_target
                except Exception:  # noqa: BLE001 — без обложки трек всё равно играет
                    cover_part.unlink(missing_ok=True)
                    cover_target = None
                    cover_mime = ""

            if self._is_cancelled(track_id) or self.store.entry(track_id) is None:
                audio_target.unlink(missing_ok=True)
                if cover_target is not None:
                    cover_target.unlink(missing_ok=True)
                return

            self.store.complete(track_id, audio_target.name, cover_file,
                                size, mime, cover_mime)
        except DownloadCancelled:
            audio_part.unlink(missing_ok=True)
        except Exception as exc:  # noqa: BLE001
            if not self._is_cancelled(track_id):
                self.store.fail(track_id, _describe_error(exc))
        finally:
            with self.lock:
                self.jobs.pop(track_id, None)
                self.cancelled.discard(track_id)

    def _run_video(self, video: dict[str, Any], video_id: int, url: str, ext: str) -> None:
        part = self.store.video_part_path(video_id, ext)
        target = self.store.video_target_path(video_id, ext)
        key = f"video:{video_id}"
        try:
            self.store.mark_downloading_video(video_id)
            hint = int(video.get("size") or 0)
            size, mime = self._fetch(url, part, video_id, True, hint,
                                     lambda: self._is_cancelled(key),
                                     self.store.set_progress_video)
            if self._is_cancelled(key):
                part.unlink(missing_ok=True)
                return
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(part, target)
            if self._is_cancelled(key) or self.store.video_entry(video_id) is None:
                target.unlink(missing_ok=True)
                return
            self.store.complete_video(video_id, target.name, size, mime)
        except DownloadCancelled:
            part.unlink(missing_ok=True)
        except Exception as exc:  # noqa: BLE001
            if not self._is_cancelled(key):
                self.store.fail_video(video_id, _describe_error(exc))
        finally:
            with self.lock:
                self.jobs.pop(key, None)
                self.cancelled.discard(key)

    def _fetch(self, address: str, target: Path, track_id: int,
               report: bool, hint: int,
               is_cancelled=None, on_progress=None) -> tuple[int, str]:
        target.parent.mkdir(parents=True, exist_ok=True)
        existing = target.stat().st_size if target.exists() else 0
        headers = {
            "User-Agent": "MyMusicDesktop/1.0",
            "Accept-Encoding": "identity",
        }
        cookie = self.cookie_provider() if self.cookie_provider else ""
        if cookie:
            headers["Cookie"] = cookie
        if existing > 0:
            headers["Range"] = f"bytes={existing}-"
        request = Request(address, headers=headers)
        try:
            response = urlopen(request, timeout=20)
        except HTTPError as exc:
            if exc.code == 416 and existing > 0 and hint > 0 and existing >= hint:
                return existing, exc.headers.get_content_type() if exc.headers else ""
            raise

        with response:
            code = response.getcode()
            mime = response.headers.get_content_type() or (
                mimetypes.guess_type(address)[0] or "application/octet-stream"
            )
            if code not in (200, 206):
                raise OSError(f"HTTP {code}")
            append = code == 206 and existing > 0
            if not append:
                existing = 0
            length_header = response.headers.get("Content-Length")
            try:
                length = int(length_header) if length_header is not None else -1
            except ValueError:
                length = -1
            total = existing + length if length >= 0 else (hint or 0)
            written = existing
            last_report = 0.0
            mode = "ab" if append else "wb"
            with open(target, mode) as handle:
                while True:
                    if is_cancelled() if is_cancelled else self._is_cancelled(track_id):
                        raise DownloadCancelled()
                    chunk = response.read(65536)
                    if not chunk:
                        break
                    handle.write(chunk)
                    written += len(chunk)
                    now = time.monotonic()
                    if report and now - last_report > 0.35:
                        if on_progress is not None:
                            on_progress(track_id, written, total)
                        else:
                            self.store.set_progress(track_id, written, total)
                        last_report = now
            return written, mime


# ---------------------------------------------------------------------------
# офлайн-API (те же ответы, что у сервера)
# ---------------------------------------------------------------------------


def serialize_entry(entry: dict[str, Any]) -> dict[str, Any]:
    track: dict[str, Any] = {}
    for field in (
        "id", "title", "artist", "album", "album_artist", "genre", "year",
        "track_no", "disc_no", "duration", "bpm", "energy", "danceability",
        "valence", "brightness", "loudness", "key_index", "key_mode", "key",
        "play_count", "completed_plays", "last_played", "skip_count", "added_at",
    ):
        if field in entry:
            track[field] = entry[field]
    cover = str(entry.get("cover_file") or "")
    track["cover_url"] = f"/api/cover/{cover}" if cover else ""
    track["audio_url"] = f"/api/audio/{int(entry.get('id') or 0)}"
    track["liked"] = bool(entry.get("liked", False))
    track["disliked"] = bool(entry.get("disliked", False))
    track["ext"] = str(entry.get("ext") or "")
    track["file_size"] = int(entry.get("bytes") or entry.get("downloaded") or 0)
    track["offline"] = True
    return track


def summarize_track(track: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": int(track.get("id") or 0),
        "title": track.get("title", ""),
        "artist": track.get("artist", ""),
        "album": track.get("album", ""),
        "duration": track.get("duration", 0),
        "cover_url": track.get("cover_url", ""),
        "audio_url": track.get("audio_url", ""),
        "liked": bool(track.get("liked", False)),
        "disliked": bool(track.get("disliked", False)),
    }


def serialize_video_entry(entry: dict[str, Any]) -> dict[str, Any]:
    video_id = int(entry.get("id") or 0)
    return {
        "id": video_id,
        "title": str(entry.get("title") or "Видео"),
        "channel": str(entry.get("channel") or ""),
        "source_url": str(entry.get("source_url") or ""),
        "duration": float(entry.get("duration") or 0),
        "size": int(entry.get("size") or 0),
        "thumbnail": str(entry.get("thumbnail") or ""),
        "added_at": float(entry.get("added_at") or 0),
        "play_count": int(entry.get("play_count") or 0),
        "last_played": entry.get("last_played"),
    }


def collection_payload(key: str, title: str, description: str,
                       tracks: list[dict[str, Any]], limit: int) -> dict[str, Any]:
    ids: list[int] = []
    covers: list[str] = []
    for track in tracks:
        if len(ids) < limit:
            ids.append(int(track.get("id") or 0))
        cover = str(track.get("cover_url") or "")
        if cover and cover not in covers and len(covers) < 4:
            covers.append(cover)
    return {
        "key": key,
        "title": title,
        "description": description,
        "count": len(tracks),
        "covers": covers,
        "track_ids": ids,
    }


def _scan_state(store: OfflineStore) -> dict[str, Any]:
    count = store.done_count()
    return {
        "running": False,
        "phase": "done",
        "total": count,
        "done": count,
        "analyzed": count,
        "added": 0,
        "removed": 0,
        "seconds": 0,
        "errors": [],
    }


def _query_names(query: dict[str, list[str]], key: str) -> list[str]:
    """Список имён из query: JSON-массив или строка через запятую."""
    raw = ((query.get(key) or [""])[0] or "").strip()
    if not raw:
        return []
    try:
        value = json.loads(raw)
        if isinstance(value, list):
            return [str(item).strip() for item in value if str(item).strip()]
    except (TypeError, ValueError):
        pass
    return [part.strip() for part in raw.split(",") if part.strip()]


def _wave_tracks(store: OfflineStore, query: dict[str, list[str]]) -> dict[str, Any]:
    try:
        limit = min(50, max(1, int((query.get("limit") or ["20"])[0])))
    except ValueError:
        limit = 20
    exclude = {int(value) for value in re.findall(r"\d+", (query.get("exclude") or [""])[0])}
    seed_raw = (query.get("seed") or [""])[0]
    try:
        seed_id = int(seed_raw) if seed_raw else 0
    except ValueError:
        seed_id = 0

    blocked_artists = {name.lower() for name in _query_names(query, "not_artists")}
    blocked_genres = {name.lower() for name in _query_names(query, "not_genres")}

    entries = []
    for entry in store.done_entries():
        if int(entry.get("id") or 0) in exclude:
            continue
        if blocked_artists and str(entry.get("artist") or "").strip().lower() in blocked_artists:
            continue
        if blocked_genres:
            genres = {
                part.strip().lower()
                for part in re.split(r"[,;/]", str(entry.get("genre") or ""))
                if part.strip()
            }
            if genres & blocked_genres:
                continue
        entries.append(entry)
    if not entries:
        return {"seed": None, "tracks": []}

    seed = next((e for e in entries if int(e.get("id") or 0) == seed_id), None)
    candidates = [e for e in entries if seed is None or int(e.get("id") or 0) != seed_id]
    def affinity(entry: dict[str, Any]) -> float:
        plays = int(entry.get("play_count") or 0)
        completed = int(entry.get("completed_plays") or 0)
        skips = int(entry.get("skip_count") or 0)
        confidence = 0.1 if plays <= 0 else min(1.0, 0.2 * plays)
        explicit = (1.0 if entry.get("liked") else 0.0) - (1.0 if entry.get("disliked") else 0.0)
        implicit = ((completed / plays) - (skips / (plays + skips)) * 0.5) if plays > 0 else 0.0
        rep = max(-1.0, min(1.0, (explicit * 0.7 + implicit * 0.3) * confidence))
        return 1.0 + 0.5 * rep if rep >= 0 else max(0.15, 1.0 + 0.85 * rep)

    if seed is not None:
        candidates.sort(key=lambda item: _similarity(seed, item) / affinity(item))
    else:
        weighted = [(random.random() ** (1.0 / max(0.15, affinity(item))), item)
                    for item in candidates]
        weighted.sort(key=lambda pair: pair[0], reverse=True)
        candidates = [item for _, item in weighted]

    return {
        "seed": seed_id if seed is not None else None,
        "tracks": [serialize_entry(entry) for entry in candidates[:limit]],
    }


def _wave_filters(store: OfflineStore) -> dict[str, Any]:
    """Все исполнители и жанры скачанной музыки для фильтра волны."""
    artist_counts: dict[str, int] = {}
    artist_names: dict[str, str] = {}
    genre_counts: dict[str, int] = {}
    genre_names: dict[str, str] = {}
    for entry in store.done_entries():
        artist = str(entry.get("artist") or "").strip()
        if artist:
            key = artist.lower()
            artist_names.setdefault(key, artist)
            artist_counts[key] = artist_counts.get(key, 0) + 1
        seen: set[str] = set()
        for part in re.split(r"[,;/]", str(entry.get("genre") or "")):
            name = part.strip()
            key = name.lower()
            if not name or key in seen:
                continue
            seen.add(key)
            genre_names.setdefault(key, name)
            genre_counts[key] = genre_counts.get(key, 0) + 1

    def items(counts: dict[str, int], names: dict[str, str]) -> list[dict[str, Any]]:
        return [
            {"name": names.get(name, name), "count": count}
            for name, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))
        ]

    return {
        "artists": items(artist_counts, artist_names),
        "genres": items(genre_counts, genre_names),
    }


def _similarity(seed: dict[str, Any], candidate: dict[str, Any]) -> float:
    bpm_diff = min(100.0, abs(float(seed.get("bpm") or 0) - float(candidate.get("bpm") or 0)))
    energy_diff = abs(float(seed.get("energy") or 0) - float(candidate.get("energy") or 0)) * 100
    valence_diff = abs(float(seed.get("valence") or 0) - float(candidate.get("valence") or 0)) * 60
    return bpm_diff + energy_diff + valence_diff


def offline_bootstrap(store: OfflineStore) -> dict[str, Any]:
    entries = store.done_entries()
    tracks = [serialize_entry(entry) for entry in entries]
    liked = [track for track in tracks if track.get("liked")]
    played = [track for track in tracks if float(track.get("last_played") or 0) > 0]
    played.sort(key=lambda item: float(item.get("last_played") or 0), reverse=True)

    artist_groups: dict[str, list[dict[str, Any]]] = {}
    genre_groups: dict[str, list[dict[str, Any]]] = {}
    for track in tracks:
        artist = str(track.get("artist") or "").strip() or "Неизвестный исполнитель"
        artist_groups.setdefault(artist, []).append(track)
        genre = str(track.get("genre") or "")
        if "," in genre:
            genre = genre.split(",", 1)[0]
        genre = genre.strip()
        if genre:
            genre_groups.setdefault(genre, []).append(track)

    newest = sorted(tracks, key=lambda item: float(item.get("added_at") or 0),
                    reverse=True)[:20]
    collections = [
        collection_payload("new", "Новое",
                           f"Последние {len(newest)} новых треков — оцените, что нравится",
                           newest, 4),
        collection_payload("offline:all", "Скачанное",
                           "Музыка на компьютере — доступна без сервера", tracks, 4),
    ]
    if liked:
        collections.append(
            collection_payload("offline:liked", "Любимое офлайн",
                               "Лайки, сохранённые на компьютере", liked, 4)
        )

    genres = [
        collection_payload(f"genre:{name}", name,
                           "Скачанные треки этого жанра", items, 4)
        for name, items in genre_groups.items()
    ]
    genres.sort(key=lambda item: item["count"], reverse=True)

    artists = []
    for name, items in artist_groups.items():
        cover = next((t.get("cover_url") for t in items if t.get("cover_url")), "")
        artists.append({"name": name, "count": len(items), "cover_url": cover})
    artists.sort(key=lambda item: item["count"], reverse=True)

    recent_entries = sorted(entries, key=lambda item: float(item.get("added_at") or 0),
                            reverse=True)[:12]
    recent = [serialize_entry(entry) for entry in recent_entries]

    if played:
        continuation = [summarize_track(track) for track in played[:10]]
    else:
        continuation = [summarize_track(track) for track in recent[:6]]

    return {
        "library": f"Скачанное · {store.root}",
        "tracks_count": len(tracks),
        "analyzed_count": len(tracks),
        "liked_count": len(liked),
        "scan": _scan_state(store),
        "collections": collections,
        "genres": genres[:8],
        "recent": recent,
        "artists": artists[:12],
        "liked_ids": [int(track.get("id") or 0) for track in liked],
        "disliked_ids": [int(track.get("id") or 0) for track in tracks if track.get("disliked")],
        "continuation": continuation,
        "offline": True,
    }


def offline_tracks(store: OfflineStore, query: dict[str, list[str]]) -> dict[str, Any]:
    needle = ((query.get("q") or [""])[0] or "").strip().lower()
    artist = (query.get("artist") or [""])[0]
    album = (query.get("album") or [""])[0]
    liked_only = (query.get("liked") or [""])[0] == "1"
    result = []
    for entry in store.done_entries():
        track = serialize_entry(entry)
        if liked_only and not track.get("liked"):
            continue
        if artist and str(track.get("artist") or "").lower() != artist.lower():
            continue
        if album and str(track.get("album") or "").lower() != album.lower():
            continue
        if needle:
            haystack = " ".join(str(track.get(key) or "") for key in
                                ("title", "artist", "album", "genre")).lower()
            if needle not in haystack:
                continue
        result.append(track)
    return {"tracks": result, "count": len(result)}


def offline_track_details(store: OfflineStore, track_id: int) -> dict[str, Any] | None:
    entry = store.entry(track_id)
    if not entry or entry.get("status") != "done":
        return None
    track = serialize_entry(entry)
    others = [e for e in store.done_entries() if int(e.get("id") or 0) != track_id]
    others.sort(key=lambda item: _similarity(entry, item))
    return {
        "track": track,
        "similar": [serialize_entry(other) for other in others[:12]],
    }


def offline_collection(store: OfflineStore, key: str) -> dict[str, Any] | None:
    if key == "new":
        title = "Новое"
        description = "Последние добавленные треки — оцените, что нравится"
        entries = sorted(store.done_entries(),
                         key=lambda item: float(item.get("added_at") or 0),
                         reverse=True)[:20]
    elif key == "offline:all":
        title, description, entries = "Скачанное", "Музыка на компьютере", store.done_entries()
    elif key == "offline:liked":
        title = "Любимое офлайн"
        description = "Лайки, сохранённые на компьютере"
        entries = [e for e in store.done_entries() if e.get("liked")]
    elif key.startswith("genre:"):
        title = key[len("genre:"):]
        description = "Скачанные треки этого жанра"
        entries = []
        for entry in store.done_entries():
            genre = str(entry.get("genre") or "")
            if "," in genre:
                genre = genre.split(",", 1)[0]
            if genre.strip().lower() == title.lower():
                entries.append(entry)
    else:
        return None
    tracks = [serialize_entry(entry) for entry in entries]
    return {
        "collection": collection_payload(key, title, description, tracks,
                                         max(1, len(tracks))),
        "tracks": tracks,
    }


# ---------------------------------------------------------------------------
# HTTP-сервер
# ---------------------------------------------------------------------------


def _copy_headers(source) -> list[tuple[str, str]]:
    skip = {"transfer-encoding", "connection", "content-encoding", "keep-alive",
            "server", "date"}
    result = []
    for key, value in source.items():
        if key.lower() in skip:
            continue
        result.append((key, value))
    return result


class DesktopHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, store: OfflineStore, downloader: Downloader,
                 settings: dict[str, Any]) -> None:
        super().__init__(address, DesktopHandler)
        self.store = store
        self.downloader = downloader
        self.settings = settings
        self.mode = "online"
        self.auto_offline = False
        self.state_lock = threading.Lock()
        self.session_cookie = ""

    def remote(self) -> str:
        return str(self.settings.get("server") or "").rstrip("/")

    def remember_cookie(self, headers) -> None:
        """Запоминает cookie входа, чтобы скачивание шло с тем же профилем."""
        if headers is None:
            return
        try:
            values = headers.get_all("Set-Cookie") or []
        except AttributeError:
            values = []
        for value in values:
            pair = value.split(";", 1)[0].strip()
            name, sep, token = pair.partition("=")
            if not sep or name.strip() != "mymusic_session":
                continue
            self.session_cookie = f"mymusic_session={token}" if token else ""

    def cookie_header(self) -> str:
        return self.session_cookie

    def set_mode(self, mode: str) -> None:
        with self.state_lock:
            self.mode = "offline" if mode == "offline" else "online"
            if self.mode == "online":
                self.auto_offline = False

    def is_offline(self) -> bool:
        with self.state_lock:
            if self.mode == "offline" or self.auto_offline:
                return True
        # Без настроенного сервера имеет смысл показывать только скачанное.
        return not self.remote() and self.store.done_count() > 0

    def fall_back(self) -> None:
        with self.state_lock:
            self.auto_offline = True


class DesktopHandler(BaseHTTPRequestHandler):
    server_version = f"MyMusicDesktop/{APP_VERSION}"
    protocol_version = "HTTP/1.1"

    # --- утилиты ------------------------------------------------------
    def log_message(self, fmt: str, *args) -> None:  # quieter logs
        if os.environ.get("MYMUSIC_VERBOSE"):
            super().log_message(fmt, *args)

    @property
    def app(self) -> DesktopHTTPServer:
        return self.server  # type: ignore[return-value]

    def send_json(self, payload: Any, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(body)
            except BrokenPipeError:
                pass

    def send_error_json(self, status: int, message: str,
                        extra_headers: dict[str, str] | None = None) -> None:
        body = json.dumps({"error": message}, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for key, value in (extra_headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(body)
            except BrokenPipeError:
                pass

    def read_body(self) -> bytes:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        return self.rfile.read(length) if length > 0 else b""

    def read_json(self) -> dict[str, Any]:
        try:
            data = json.loads(self.read_body() or b"{}")
            return data if isinstance(data, dict) else {}
        except (ValueError, json.JSONDecodeError):
            return {}

    def redirect(self, location: str, status: int = HTTPStatus.SEE_OTHER) -> None:
        self.send_response(status)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def local_origin_ok(self) -> bool:
        """Не даём чужим сайтам отправлять POST в локальный клиент.

        Origin проверяется здесь, потому что наружу запрос уходит без него:
        удалённый сервер видит обычный локальный запрос прокси.
        """
        origin = self.headers.get("Origin")
        if not origin:
            return True
        host = self.headers.get("Host") or ""
        return urlparse(origin).netloc == host

    # --- маршрутизация -------------------------------------------------
    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        query = parse_qs(parsed.query)

        try:
            if path.startswith("/local/"):
                self.handle_local_get(path, query)
                return
            if path == "/settings":
                self.serve_settings(query)
                return
            if path.startswith("/api/"):
                if self.app.is_offline():
                    self.handle_offline_get(path, query)
                else:
                    self.proxy("GET")
                return
            self.serve_static(path)
        except BrokenPipeError:
            pass
        except Exception as exc:  # noqa: BLE001
            try:
                self.send_error_json(500, str(exc))
            except Exception:  # noqa: BLE001
                pass

    def do_HEAD(self) -> None:  # noqa: N802
        self.do_GET()

    def do_DELETE(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path == "/api/local/remove-video":
            body = self.read_json()
            try:
                video_id = int(body.get("id") or 0)
            except (TypeError, ValueError):
                video_id = 0
            self.app.downloader.remove_video(video_id)
            self.send_json(self.status_payload())
            return
        if path.startswith("/api/local/"):
            self.send_error_json(404, "not found")
            return
        if self.app.is_offline():
            if path.startswith("/api/videos/"):
                self.handle_offline_delete(path)
                return
            self.send_error_json(503, "Сервер недоступен в офлайн-режиме")
            return
        self.proxy("DELETE")

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        try:
            if path.startswith("/local/"):
                self.handle_local_post(path)
                return
            if path == "/settings":
                self.save_settings_form()
                return
            if path.startswith("/api/"):
                if not self.local_origin_ok():
                    self.send_error_json(403, "Запрос с чужого сайта отклонён.")
                    return
                if self.app.is_offline():
                    self.handle_offline_post(path)
                else:
                    self.proxy("POST")
                return
            self.send_error_json(404, "not found")
        except BrokenPipeError:
            pass
        except Exception as exc:  # noqa: BLE001
            try:
                self.send_error_json(500, str(exc))
            except Exception:  # noqa: BLE001
                pass

    # --- локальный API для моста --------------------------------------
    def handle_local_get(self, path: str, query: dict[str, list[str]]) -> None:
        if path == "/local/status":
            self.send_json(self.status_payload())
        elif path == "/local/ping":
            self.send_json({
                "app": "mymusic-desktop",
                "version": APP_VERSION,
                "mode": self.app.mode,
                "offline": self.app.is_offline(),
                "server": self.app.remote(),
            })
        elif path == "/local/tracks":
            self.send_json({"tracks": self.local_tracks_payload()})
        elif path.startswith("/local/audio/"):
            try:
                track_id = int(path.rsplit("/", 1)[1])
            except ValueError:
                self.send_error_json(400, "bad id")
                return
            target = self.app.store.audio_path(track_id)
            if target is None:
                self.send_error_json(404, "file missing")
            else:
                self.serve_file_range(target, self.app.store.audio_mime(track_id))
        elif path.startswith("/local/cover/"):
            self.serve_stored_cover(path[len("/local/cover/"):])
        elif path == "/local/test":
            url = (query.get("url") or [""])[0] or self.app.remote()
            ok, message = check_remote(url)
            self.send_json({"ok": ok, "url": url, "message": message})
        else:
            self.send_error_json(404, "not found")

    def local_tracks_payload(self) -> list[dict[str, Any]]:
        tracks = []
        for entry in self.app.store.done_entries():
            track = serialize_entry(entry)
            track["local"] = True
            track["imported"] = bool(entry.get("imported", False))
            if track.get("cover_url"):
                track["cover_url"] = "/local/cover/" + str(entry.get("cover_file") or "")
            track["audio_url"] = f"/local/audio/{int(entry.get('id') or 0)}"
            tracks.append(track)
        return tracks

    def handle_local_post(self, path: str) -> None:
        body = self.read_json()
        if path == "/local/download":
            tracks = body.get("tracks")
            if tracks is None and body.get("id") is not None:
                tracks = [body]
            if not isinstance(tracks, list):
                self.send_error_json(400, "tracks expected")
                return
            self.app.downloader.download_all([t for t in tracks if isinstance(t, dict)])
            self.send_json(self.status_payload())
        elif path == "/local/remove":
            try:
                track_id = int(body.get("id") or 0)
            except (TypeError, ValueError):
                self.send_error_json(400, "bad id")
                return
            self.app.downloader.remove(track_id)
            self.send_json(self.status_payload())
        elif path == "/local/download-video":
            video = body.get("video")
            if not isinstance(video, dict) and body.get("id") is not None:
                video = body
            if not isinstance(video, dict):
                self.send_error_json(400, "video expected")
                return
            self.app.downloader.download_video(video)
            self.send_json(self.status_payload())
        elif path == "/local/remove-video":
            try:
                video_id = int(body.get("id") or 0)
            except (TypeError, ValueError):
                self.send_error_json(400, "bad id")
                return
            self.app.downloader.remove_video(video_id)
            self.send_json(self.status_payload())
        elif path == "/local/set-liked":
            try:
                track_id = int(body.get("id") or 0)
            except (TypeError, ValueError):
                track_id = 0
            self.app.store.set_liked(track_id, bool(body.get("liked")))
            self.send_json({"ok": True})
        elif path == "/local/set-disliked":
            try:
                track_id = int(body.get("id") or 0)
            except (TypeError, ValueError):
                track_id = 0
            self.app.store.set_disliked(track_id, bool(body.get("disliked")))
            self.send_json({"ok": True})
        elif path == "/local/record-play":
            try:
                track_id = int(body.get("id") or 0)
            except (TypeError, ValueError):
                track_id = 0
            if body.get("finish"):
                self.app.store.finish_play(track_id, bool(body.get("completed")))
            else:
                self.app.store.record_play(track_id)
            self.send_json({"ok": True})
        elif path == "/local/record-skip":
            try:
                self.app.store.record_skip(int(body.get("id") or 0))
            except (TypeError, ValueError):
                pass
            self.send_json({"ok": True})
        elif path == "/local/remove-all":
            self.app.downloader.remove_all()
            self.send_json(self.status_payload())
        elif path == "/local/mode":
            self.app.set_mode(str(body.get("mode") or "online"))
            self.send_json(self.status_payload())
        elif path == "/local/settings":
            try:
                self.app.settings["server"] = normalize_server(str(body.get("server") or ""))
            except ValueError as exc:
                self.send_error_json(400, str(exc))
                return
            save_settings(self.app.settings)
            self.send_json({"ok": True, "server": self.app.settings["server"]})
        else:
            self.send_error_json(404, "not found")

    def status_payload(self) -> dict[str, Any]:
        payload = self.app.store.status_payload()
        payload.update({
            "offline": self.app.is_offline(),
            "mode": self.app.mode,
            "server": self.app.remote(),
            "auto_offline": self.app.auto_offline,
        })
        return payload

    # --- офлайн-API -----------------------------------------------------
    def handle_offline_get(self, path: str, query: dict[str, list[str]]) -> None:
        store = self.app.store
        if path == "/api/bootstrap":
            self.send_json(offline_bootstrap(store))
        elif path == "/api/tracks":
            self.send_json(offline_tracks(store, query))
        elif path.startswith("/api/tracks/"):
            try:
                track_id = int(path.rsplit("/", 1)[1])
            except ValueError:
                self.send_error_json(400, "bad id")
                return
            data = offline_track_details(store, track_id)
            if data is None:
                self.send_error_json(404, "track not found")
            else:
                self.send_json(data)
        elif path == "/api/wave":
            self.send_json(_wave_tracks(store, query))
        elif path == "/api/wave/filters":
            self.send_json(_wave_filters(store))
        elif path == "/api/collection" or path.startswith("/api/collection/"):
            key = (query.get("key") or [""])[0]
            if path.startswith("/api/collection/"):
                key = path.split("/api/collection/", 1)[1]
            data = offline_collection(store, key)
            if data is None:
                self.send_error_json(404, "collection not found")
            else:
                self.send_json(data)
        elif path == "/api/scan":
            self.send_json({"scan": _scan_state(store)})
        elif path == "/api/videos":
            videos = [serialize_video_entry(v) for v in store.done_videos()]
            self.send_json({"items": videos, "total": len(videos)})
        elif path.startswith("/api/video/") and path.endswith("/play"):
            try:
                video_id = int(path.rsplit("/", 2)[-2])
            except ValueError:
                self.send_error_json(400, "bad id")
                return
            store.record_video_play(video_id)
            self.send_json({"ok": True})
        elif path.startswith("/api/video/"):
            try:
                video_id = int(path.rsplit("/", 1)[1])
            except ValueError:
                self.send_error_json(400, "bad id")
                return
            target = store.video_path(video_id)
            if target is None:
                self.send_error_json(404, "file missing")
            else:
                self.serve_file_range(target, store.video_mime(video_id))
        elif path.startswith("/api/cover/"):
            self.serve_stored_cover(path[len("/api/cover/"):])
        elif path.startswith("/api/audio/"):
            try:
                track_id = int(path.rsplit("/", 1)[1])
            except ValueError:
                self.send_error_json(400, "bad id")
                return
            target = store.audio_path(track_id)
            if target is None:
                self.send_error_json(404, "file missing")
            else:
                self.serve_file_range(target, store.audio_mime(track_id))
        else:
            self.send_error_json(404, "not found")

    def handle_offline_post(self, path: str) -> None:
        body = self.read_json()
        store = self.app.store
        if path == "/api/like":
            try:
                track_id = int(body.get("id") or 0)
            except (TypeError, ValueError):
                track_id = 0
            liked = bool(body.get("liked"))
            store.set_liked(track_id, liked)
            self.send_json({"ok": True, "id": track_id, "liked": liked})
        elif path == "/api/dislike":
            try:
                track_id = int(body.get("id") or 0)
            except (TypeError, ValueError):
                track_id = 0
            disliked = bool(body.get("disliked"))
            store.set_disliked(track_id, disliked)
            self.send_json({"ok": True, "id": track_id, "disliked": disliked})
        elif path == "/api/play":
            try:
                track_id = int(body.get("id") or 0)
                if body.get("finish"):
                    store.finish_play(track_id, bool(body.get("completed")))
                else:
                    store.record_play(track_id)
            except (TypeError, ValueError):
                pass
            self.send_json({"ok": True})
        elif path == "/api/skip":
            try:
                store.record_skip(int(body.get("id") or 0))
            except (TypeError, ValueError):
                pass
            self.send_json({"ok": True})
        elif path == "/api/scan":
            self.send_json({"started": False, "scan": _scan_state(store)})
        else:
            self.send_error_json(404, "not found")

    def handle_offline_delete(self, path: str) -> None:
        if path.startswith("/api/videos/"):
            try:
                video_id = int(path.rsplit("/", 1)[1])
            except ValueError:
                self.send_error_json(400, "bad id")
                return
            self.app.downloader.remove_video(video_id)
            self.send_json({"ok": True})
            return
        self.send_error_json(404, "not found")

    # --- прокси к серверу ----------------------------------------------
    def proxy(self, method: str) -> None:
        remote = self.app.remote()
        if not remote:
            self.send_error_json(
                502,
                "Сервер MyMusic не настроен. Откройте «Настройки приложения» "
                "и укажите адрес компьютера с фонотекой.",
            )
            return

        body = self.read_body() if method == "POST" else b""
        headers = {
            "User-Agent": "MyMusicDesktop/1.0",
            "Accept-Encoding": "identity",
            "Accept": self.headers.get("Accept") or "application/json",
        }
        for name in ("Range", "Content-Type", "If-None-Match", "If-Modified-Since",
                     "Cookie"):
            value = self.headers.get(name)
            if value:
                headers[name] = value
        if headers.get("Cookie"):
            # Браузер уже авторизован (например, после перезапуска клиента) —
            # запомним cookie, чтобы фоновое скачивание шло от того же профиля.
            self.app.session_cookie = headers["Cookie"]

        request = Request(remote + self.path, data=body or None, headers=headers,
                          method=method)
        try:
            response = urlopen(request, timeout=PROXY_TIMEOUT)
        except HTTPError as exc:
            # Сервер ответил, но с ошибкой — передаём её как есть.
            self.app.remember_cookie(exc.headers)
            if exc.code in (502, 503, 504) and self.path.startswith("/api/bootstrap"):
                if self.app.store.done_count() > 0:
                    self.app.fall_back()
                    self.handle_offline_get(urlparse(self.path).path,
                                            parse_qs(urlparse(self.path).query))
                    return
            data = b""
            try:
                data = exc.read()
            except Exception:  # noqa: BLE001
                pass
            self.send_response(exc.code)
            self.send_header("Content-Type",
                             exc.headers.get("Content-Type", "application/json; charset=utf-8")
                             if exc.headers else "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if self.command != "HEAD" and data:
                try:
                    self.wfile.write(data)
                except BrokenPipeError:
                    pass
            return
        except (URLError, TimeoutError, OSError) as exc:
            if self.path.startswith("/api/bootstrap") and self.app.store.done_count() > 0:
                self.app.fall_back()
                self.handle_offline_get(urlparse(self.path).path,
                                        parse_qs(urlparse(self.path).query))
                return
            self.send_error_json(502, _unavailable_message(exc),
                                 extra_headers={"X-MyMusic-Server-Down": "1"})
            return

        with response:
            self.app.remember_cookie(response.headers)
            self.send_response(response.getcode())
            for key, value in _copy_headers(response.headers):
                self.send_header(key, value)
            if not response.headers.get("Content-Length"):
                self.send_header("Connection", "close")
                self.close_connection = True
            self.end_headers()
            if method == "HEAD" or self.command == "HEAD":
                return
            try:
                while True:
                    chunk = response.read(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
            except BrokenPipeError:
                pass

    # --- статика --------------------------------------------------------
    def serve_static(self, path: str) -> None:
        if path == "/":
            path = "/index.html"
            if not self.app.remote() and self.app.store.done_count() == 0:
                self.redirect("/settings?first=1")
                return

        web_root = config.WEB_DIR.resolve()
        target = (web_root / path.lstrip("/")).resolve()
        if not target.is_relative_to(web_root) or not target.is_file():
            self.send_error_json(404, "not found")
            return

        if target.name == "index.html":
            data = target.read_bytes()
            snapshot = {
                "offline": self.app.is_offline(),
                "server": self.app.remote(),
                "status": self.app.store.status_payload(),
                "local_tracks": self.local_tracks_payload(),
            }
            inject = (
                "<script>window.__MYMUSIC_DESKTOP__="
                + json.dumps(snapshot, ensure_ascii=False).replace("</", "<\\/")
                + ";</script><script src=\"/desktop-bridge.js\"></script>"
            )
            data = data.replace(b"<script src=\"/app.js\"></script>",
                                inject.encode("utf-8") + b"<script src=\"/app.js\"></script>")
            self.send_bytes(data, "text/html; charset=utf-8", "no-cache")
            return

        data = target.read_bytes()
        mime = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        self.send_bytes(data, mime, "no-cache")

    def send_bytes(self, data: bytes, mime: str, cache: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", cache)
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(data)
            except BrokenPipeError:
                pass

    def serve_stored_cover(self, name: str) -> None:
        clean = name.rsplit("/", 1)[-1]
        try:
            track_id = int(clean.split(".", 1)[0])
        except (ValueError, IndexError):
            self.send_error_json(404, "cover not found")
            return
        target = self.app.store.cover_path(track_id)
        if target is None or not target.is_file():
            self.send_error_json(404, "cover not found")
            return
        self.send_bytes(target.read_bytes(), self.app.store.cover_mime(track_id),
                        "public, max-age=31536000, immutable")

    def serve_file_range(self, target: Path, mime: str) -> None:
        try:
            size = target.stat().st_size
        except OSError:
            self.send_error_json(404, "file missing")
            return
        start, end = 0, size - 1
        status = HTTPStatus.OK
        range_header = self.headers.get("Range")
        if range_header:
            match = re.match(r"bytes=(\d*)-(\d*)", range_header)
            if match:
                if match.group(1):
                    start = int(match.group(1))
                if match.group(2):
                    end = min(int(match.group(2)), size - 1)
                if start >= size or end < start:
                    self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                status = HTTPStatus.PARTIAL_CONTENT
        length = end - start + 1
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        if status == HTTPStatus.PARTIAL_CONTENT:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        if self.command == "HEAD":
            return
        try:
            with open(target, "rb") as handle:
                handle.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = handle.read(min(65536, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except BrokenPipeError:
            return

    # --- настройки ------------------------------------------------------
    def serve_settings(self, query: dict[str, list[str]]) -> None:
        first = (query.get("first") or [""])[0] == "1"
        saved = (query.get("saved") or [""])[0] == "1"
        error = (query.get("error") or [""])[0] == "1"
        self.send_bytes(settings_html(self.app, first=first, saved=saved,
                                      error=error).encode("utf-8"),
                        "text/html; charset=utf-8", "no-store")

    def save_settings_form(self) -> None:
        raw = self.read_body().decode("utf-8", "replace")
        form = parse_qs(raw)
        value = (form.get("server") or [""])[0]
        try:
            server = normalize_server(value)
        except ValueError:
            self.redirect("/settings?error=1")
            return
        self.app.settings["server"] = server
        save_settings(self.app.settings)
        with self.app.state_lock:
            self.app.auto_offline = False
        self.redirect("/settings?saved=1")


# ---------------------------------------------------------------------------
# проверка сервера и страница настроек
# ---------------------------------------------------------------------------


def check_remote(url: str, timeout: float = 4.0) -> tuple[bool, str]:
    try:
        server = normalize_server(url)
    except ValueError as exc:
        return False, str(exc)
    if not server:
        return False, "Адрес не указан"
    try:
        with urlopen(Request(server + "/api/auth/status", headers={
            "User-Agent": "MyMusicDesktop/1.0",
            "Accept-Encoding": "identity",
        }), timeout=timeout) as response:
            data = json.loads(response.read().decode("utf-8", "replace") or "{}")
        if isinstance(data, dict) and ("authenticated" in data or "registration_open" in data):
            return True, "Сервер отвечает"
        return False, "По этому адресу отвечает не MyMusic"
    except HTTPError as exc:
        if exc.code in (401, 403):
            return True, "Сервер отвечает, нужен вход"
        return False, f"Сервер вернул HTTP {exc.code}"
    except (URLError, TimeoutError, OSError, ValueError) as exc:
        return False, _describe_error(exc)


def settings_html(app: DesktopHTTPServer, first: bool = False, saved: bool = False,
                  error: bool = False) -> str:
    status = app.store.status_payload()
    server = html.escape(app.remote())
    offline = app.is_offline()
    mode = "Офлайн" if offline else "Онлайн"
    if offline and app.auto_offline:
        mode = "Офлайн (сервер недоступен)"
    mode_class = "offline" if offline else "online"
    downloaded = f"{status['count']} · {human_bytes(status['bytes'])}"
    library = html.escape(str(app.store.root))

    intro = ""
    if first:
        intro = """
        <div class="notice">
          <b>Первый запуск.</b> Укажите адрес компьютера, на котором запущен
          сервер MyMusic. На нём сервер должен слушать сеть:
          <code>MYMUSIC_HOST=0.0.0.0 python3 -m mymusic serve</code>,
          а порт <code>8765</code> — быть доступен с этого компьютера.
        </div>"""
    elif saved:
        intro = '<div class="notice ok">Настройки сохранены.</div>'
    elif error:
        intro = ('<div class="notice bad">Не удалось сохранить адрес. '
                 'Укажите его в виде <code>http://192.168.1.10:8765</code>.</div>')

    return f"""<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="theme-color" content="#ffdd55">
<title>MyMusic — настройки компьютера</title>
<script src="/settings-theme.js"></script>
<style>
  :root {{ color-scheme: dark; --bg:#0a0a0e; --bg-soft:#0f0f16; --panel:#14141c;
           --line:#23232e; --text:#f4f4f7; --muted:#9797a6;
           --accent:#ffdd55; --accent-ink:#17130a; --accent-bg:rgba(255,221,85,.13);
           --accent-glow:rgba(255,221,85,.14); --accent-line:rgba(255,221,85,.30); }}
  html[data-theme="ocean"] {{ --bg:#081018; --bg-soft:#0d1823; --panel:#12202e;
           --line:#1d3448; --text:#eef7ff; --muted:#93a9bd; --accent:#67d4ff;
           --accent-ink:#041821; }}
  html[data-theme="violet"] {{ --bg:#100d16; --bg-soft:#17131f; --panel:#1d1828;
           --line:#332a45; --text:#f7f3ff; --muted:#aaa0be; --accent:#c79bff;
           --accent-ink:#1a1024; }}
  html[data-theme="light"] {{ color-scheme: light; --bg:#f5f3ee; --bg-soft:#ece8e0;
           --panel:#ffffff; --line:#d8d1c4; --text:#1f1d19; --muted:#666055;
           --accent:#d69a00; --accent-ink:#2a1f00; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; min-height:100vh; background:radial-gradient(900px 500px at 20% 0%, var(--accent-glow), transparent 60%), var(--bg);
         color:var(--text); font-family:"Inter","Segoe UI",system-ui,sans-serif; font-size:14px; }}
  .wrap {{ max-width:760px; margin:0 auto; padding:40px 22px 70px; }}
  .brand {{ display:flex; align-items:center; gap:12px; margin-bottom:26px; }}
  .mark {{ width:44px; height:44px; border-radius:12px; background:var(--accent); color:var(--accent-ink);
           display:grid; place-items:center; font-size:24px; font-weight:800; }}
  .brand b {{ font-size:17px; display:block; }}
  .brand span {{ color:var(--muted); font-size:12px; }}
  h1 {{ font-size:23px; margin:0 0 8px; }}
  p.lead {{ color:var(--muted); line-height:1.55; margin:0 0 22px; }}
  .cards {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(160px,1fr)); gap:12px; margin-bottom:22px; }}
  .card {{ background:var(--panel); border:1px solid var(--line); border-radius:14px; padding:14px 16px; }}
  .card small {{ color:var(--muted); display:block; font-size:11px; text-transform:uppercase;
                 letter-spacing:.08em; margin-bottom:7px; }}
  .card b {{ font-size:15px; word-break:break-word; }}
  .pill {{ display:inline-block; padding:3px 9px; border-radius:999px; font-size:11.5px; font-weight:700; }}
  .pill.online {{ background:rgba(74,222,128,.14); color:#7ee2a1; }}
  .pill.offline {{ background:rgba(255,221,85,.14); color:var(--accent); }}
  form.panel {{ background:var(--panel); border:1px solid var(--line); border-radius:16px; padding:20px; margin-bottom:18px; }}
  label {{ display:block; font-weight:650; margin-bottom:7px; }}
  input[type=text] {{ width:100%; padding:12px 14px; border-radius:10px; border:1px solid var(--line);
                       background:var(--bg-soft); color:var(--text); font:inherit; outline:none; }}
  input[type=text]:focus {{ border-color:var(--accent); }}
  .hint {{ color:var(--muted); font-size:12px; line-height:1.5; margin:8px 0 0; }}
  .actions {{ display:flex; gap:10px; flex-wrap:wrap; margin-top:16px; }}
  button, .btn {{ border:0; border-radius:10px; padding:11px 16px; font:inherit; font-weight:650;
                  cursor:pointer; text-decoration:none; display:inline-flex; align-items:center; gap:7px; }}
  .primary {{ background:var(--accent); color:var(--accent-ink); }}
  .ghost {{ background:var(--bg-soft); color:var(--text); border:1px solid var(--line); }}
  .danger {{ background:rgba(255,107,129,.12); color:#ff9aa9; border:1px solid rgba(255,107,129,.3); }}
  .notice {{ background:var(--accent-bg); border:1px solid var(--accent-line);
             border-radius:12px; padding:14px 16px; line-height:1.55; margin-bottom:18px; }}
  .notice.ok {{ background:rgba(74,222,128,.08); border-color:rgba(74,222,128,.25); }}
  .notice.bad {{ background:rgba(255,107,129,.08); border-color:rgba(255,107,129,.28); }}
  code {{ background:var(--bg-soft); border:1px solid var(--line); border-radius:6px; padding:2px 6px;
          font-size:12px; word-break:break-all; }}
  .result {{ margin-top:12px; font-size:12.5px; color:var(--muted); }}
  .result.ok {{ color:#7ee2a1; }}
  .result.bad {{ color:#ff9aa9; }}
  .section {{ margin-top:26px; }}
  .section h2 {{ font-size:15px; margin:0 0 10px; }}
</style>
</head>
<body>
<div class="wrap">
  <div class="brand">
    <div class="mark">♪</div>
    <div><b>MyMusic</b><span>клиент для компьютера</span></div>
  </div>

  <h1>Настройки</h1>
  <p class="lead">Плеер работает на этом компьютере, а музыка и рекомендации
     остаются на сервере MyMusic. Скачанные треки можно слушать без сервера.</p>
  {intro}

  <div class="cards">
    <div class="card"><small>Режим</small><b><span class="pill {mode_class}">{mode}</span></b></div>
    <div class="card"><small>Сервер</small><b>{server or "не указан"}</b></div>
    <div class="card"><small>Скачано</small><b>{downloaded}</b></div>
  </div>

  <form class="panel" method="post" action="/settings">
    <label for="server">Адрес сервера MyMusic</label>
    <input id="server" name="server" type="text" spellcheck="false"
           placeholder="http://192.168.1.10:8765" value="{server}">
    <p class="hint">IP-адрес или имя компьютера с фонотекой и порт сервера.
       Например, <code>http://192.168.1.10:8765</code> или адрес в Tailscale.
       Оставьте пустым, чтобы слушать только скачанное.</p>
    <div class="actions">
      <button class="primary" type="submit">Сохранить</button>
      <button class="ghost" type="button" id="test-btn">Проверить связь</button>
      <a class="ghost btn" id="appearance-link" href="/?appearance=1">Темы и оформление</a>
      <a class="ghost btn" id="open-player" href="/">Открыть плеер</a>
    </div>
    <div class="result" id="test-result"></div>
  </form>

  <div class="section panel">
    <h2>Скачанная музыка</h2>
    <p class="hint">Треки хранятся здесь: <code>{library}</code><br>
       Они остаются на компьютере и доступны, даже если сервер выключен.</p>
    <div class="actions">
      <button class="ghost" type="button" id="offline-btn">Слушать скачанное</button>
      <button class="ghost" type="button" id="online-btn">Вернуться онлайн</button>
      <button class="danger" type="button" id="remove-all-btn">Удалить все скачанные треки</button>
    </div>
    <div class="result" id="action-result"></div>
  </div>

  <div class="section">
    <h2>Как включить сервер на другом компьютере</h2>
    <p class="hint">На компьютере с музыкой запустите:</p>
    <p><code>MYMUSIC_HOST=0.0.0.0 python3 -m mymusic serve</code></p>
    <p class="hint">Затем укажите его адрес выше. Порт по умолчанию — 8765.
       Если компьютеры не видят друг друга, проверьте фаервол и используйте
       Tailscale или другую частную сеть.</p>
  </div>
</div>
<script>
  const serverInput = document.getElementById('server');
  const testBtn = document.getElementById('test-btn');
  const testResult = document.getElementById('test-result');
  testBtn.addEventListener('click', async () => {{
    testResult.className = 'result';
    testResult.textContent = 'Проверяю…';
    try {{
      const response = await fetch('/local/test?url=' + encodeURIComponent(serverInput.value));
      const data = await response.json();
      testResult.className = 'result ' + (data.ok ? 'ok' : 'bad');
      testResult.textContent = data.ok ? 'Сервер отвечает — можно сохранять.'
                                       : (data.message || 'Сервер не отвечает');
    }} catch (error) {{
      testResult.className = 'result bad';
      testResult.textContent = 'Не удалось проверить адрес';
    }}
  }});

  async function mode(modeName) {{
    const result = document.getElementById('action-result');
    try {{
      const response = await fetch('/local/mode', {{
        method: 'POST', headers: {{ 'Content-Type': 'application/json' }},
        body: JSON.stringify({{ mode: modeName }})
      }});
      if (!response.ok) throw new Error('HTTP ' + response.status);
      location.href = '/';
    }} catch (error) {{
      result.className = 'result bad';
      result.textContent = 'Не удалось переключить режим';
    }}
  }}
  const openPlayer = document.getElementById('open-player');
  if (openPlayer) {{
    openPlayer.addEventListener('click', (event) => {{
      // В окне приложения плеер уже открыт — просто закрываем настройки.
      if (window.opener && !window.opener.closed) {{
        event.preventDefault();
        window.close();
      }}
    }});
  }}

  const appearanceLink = document.getElementById('appearance-link');
  if (appearanceLink) {{
    appearanceLink.addEventListener('click', (event) => {{
      // Если настройки открыты поверх плеера, показываем темы в самом плеере.
      if (window.opener && !window.opener.closed) {{
        try {{
          if (typeof window.opener.mymusicOpenAppearance === 'function') {{
            event.preventDefault();
            window.opener.mymusicOpenAppearance();
            window.opener.focus();
            window.close();
          }}
        }} catch (error) {{ /* откроем страницу плеера обычным переходом */ }}
      }}
    }});
  }}

  document.getElementById('offline-btn').addEventListener('click', () => mode('offline'));
  document.getElementById('online-btn').addEventListener('click', () => mode('online'));

  document.getElementById('remove-all-btn').addEventListener('click', async () => {{
    const result = document.getElementById('action-result');
    if (!confirm('Удалить все скачанные треки с этого компьютера?')) return;
    try {{
      await fetch('/local/remove-all', {{ method: 'POST' }});
      result.className = 'result ok';
      result.textContent = 'Скачанные треки удалены.';
      setTimeout(() => location.reload(), 700);
    }} catch (error) {{
      result.className = 'result bad';
      result.textContent = 'Не удалось удалить треки';
    }}
  }});
</script>
</body>
</html>"""


# ---------------------------------------------------------------------------
# запуск
# ---------------------------------------------------------------------------


def open_browser(url: str) -> None:
    """Открывает отдельное окно Chromium, если он есть, иначе браузер по умолчанию."""
    candidates = (
        "chromium", "chromium-browser", "google-chrome-stable", "google-chrome",
        "brave", "brave-browser", "microsoft-edge-stable", "vivaldi-stable",
    )
    for name in candidates:
        path = shutil.which(name)
        if not path:
            continue
        try:
            subprocess.Popen(
                [path, f"--app={url}", "--class=MyMusic", "--name=MyMusic"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return
        except OSError:
            continue
    try:
        webbrowser.open(url)
    except Exception:  # noqa: BLE001
        print(f"Откройте в браузере: {url}")


def _probe_existing(port: int) -> bool:
    try:
        with urlopen(f"http://127.0.0.1:{port}/local/ping", timeout=1.5) as response:
            data = json.loads(response.read().decode("utf-8", "replace") or "{}")
        return isinstance(data, dict) and data.get("app") == "mymusic-desktop"
    except Exception:  # noqa: BLE001
        return False


def run(server: str | None = None, port: int = 0, data: str | None = None,
        offline: bool = False, ui: str = "auto") -> int:
    """Запуск клиента.

    ``ui``: ``window`` — своё окно GTK, ``browser`` — окно браузера,
    ``none`` — только локальный сервер (для автозапуска и тестов).
    ``auto`` — окно GTK, если он есть, иначе браузер.
    """
    settings = load_settings()
    if server is not None:
        try:
            settings["server"] = normalize_server(server)
        except ValueError as exc:
            print(f"MyMusic: {exc}", file=sys.stderr)
            return 2
        save_settings(settings)

    listen_port = int(port or settings.get("port") or DEFAULT_PORT)
    data_dir = Path(data).expanduser() if data else default_data_dir()
    store = OfflineStore(data_dir / "offline")
    downloader = Downloader(store)

    want_window = ui in ("auto", "window") and desktop_app.available()
    if ui == "window" and not want_window:
        print("MyMusic: нет GTK/WebKitGTK — открываю в браузере.", file=sys.stderr)
        ui = "browser"

    try:
        httpd = DesktopHTTPServer(("127.0.0.1", listen_port), store, downloader, settings)
    except OSError as exc:
        downloader.shutdown()
        if exc.errno in (errno.EADDRINUSE, 98) and _probe_existing(listen_port):
            url = f"http://127.0.0.1:{listen_port}/"
            print(f"MyMusic уже запущен: {url}")
            if want_window:
                # Gtk.Application с тем же application_id сам активирует окно
                # уже запущенного экземпляра. Отдельный activate_existing()
                # здесь не нужен: он оставлял зарегистрированный D-Bus-путь
                # в этом же процессе, из-за чего новое окно не открывалось,
                # если старый экземпляр работал без окна (без DISPLAY).
                try:
                    return desktop_app.run(
                        url,
                        icon_source=config.PROJECT_DIR / "desktop" / "mymusic.svg",
                        profile_dir=default_data_dir() / "webkit",
                        cache_dir=cache_dir() / "webkit",
                    )
                except Exception as error:  # noqa: BLE001 — GUI может быть недоступен
                    print(f"MyMusic: окно не открылось ({error}); открываю в браузере.",
                          file=sys.stderr)
                    open_browser(url)
                    return 0
            elif ui == "browser":
                open_browser(url)
            return 0
        print(
            f"MyMusic: не удалось занять порт {listen_port}: {exc}\n"
            f"Попробуйте другой порт: mymusic-desktop --port {listen_port + 1}",
            file=sys.stderr,
        )
        return 1

    if offline:
        httpd.set_mode("offline")

    # Скачивание идёт напрямую на сервер, поэтому cookie входа из прокси
    # нужно передать в фоновые загрузки.
    downloader.cookie_provider = httpd.cookie_header

    url = f"http://127.0.0.1:{listen_port}/"
    first_run = not settings.get("server") and store.done_count() == 0
    target = url + ("settings?first=1" if first_run else "")
    print(f"MyMusic для компьютера: {url}")
    print(f"Сервер MyMusic:         {settings.get('server') or 'не настроен'}")
    print(f"Скачанное:              {store.root} ({store.done_count()} треков)")

    server_thread = threading.Thread(target=httpd.serve_forever,
                                     name="mymusic-http", daemon=True)
    server_thread.start()
    for _ in range(100):
        if _probe_existing(listen_port) or not server_thread.is_alive():
            break
        time.sleep(0.05)

    stopped = threading.Event()

    def shutdown() -> None:
        if stopped.is_set():
            return
        stopped.set()
        httpd.shutdown()
        httpd.server_close()
        downloader.shutdown()

    try:
        if want_window:
            icon = config.PROJECT_DIR / "desktop" / "mymusic.svg"
            return desktop_app.run(target, on_close=shutdown, icon_source=icon,
                                   profile_dir=default_data_dir() / "webkit",
                                   cache_dir=cache_dir() / "webkit")
        if ui == "browser":
            threading.Timer(0.5, lambda: open_browser(target)).start()
        else:
            print("Окно не открывается: локальный сервер работает в фоне.")
        print("Ctrl+C — остановить")
        while not stopped.is_set():
            time.sleep(3600)
    except KeyboardInterrupt:
        print("\nПока!")
    finally:
        shutdown()
    return 0


def build_parser():
    import argparse

    parser = argparse.ArgumentParser(
        prog="mymusic-desktop",
        description="MyMusic для компьютера: прокси к серверу и офлайн-режим",
    )
    parser.add_argument("--server", default=None,
                        help="адрес сервера MyMusic, например http://192.168.1.10:8765")
    parser.add_argument("--port", type=int, default=0,
                        help=f"локальный порт (по умолчанию {DEFAULT_PORT})")
    parser.add_argument("--data", default=None,
                        help="каталог для скачанных треков")
    parser.add_argument("--offline", action="store_true",
                        help="сразу открыть скачанное, без сервера")
    parser.add_argument("--window", dest="ui", action="store_const", const="window",
                        help="открыть своё окно приложения (по умолчанию)")
    parser.add_argument("--browser", dest="ui", action="store_const", const="browser",
                        help="открыть интерфейс в окне браузера")
    parser.add_argument("--no-window", "--no-browser", dest="ui",
                        action="store_const", const="none",
                        help="только локальный сервер, без окна")
    parser.set_defaults(ui="auto")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return run(server=args.server, port=args.port, data=args.data,
               offline=args.offline, ui=args.ui)


if __name__ == "__main__":
    raise SystemExit(main())
