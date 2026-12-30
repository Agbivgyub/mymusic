"""Загрузка аудио с YouTube через yt-dlp.

Модуль намеренно не скачивает ничего сам по себе: сервер вызывает
:func:`download_audio` только после явного подтверждения пользователя
(предупреждение об авторских правах в интерфейсе). Ссылка проверяется,
команда собирается списком аргументов без shell — это исключает подстановку
команд.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

# Только YouTube: чужие ссылки не должны попадать в yt-dlp.
ALLOWED_HOSTS = {
    "youtube.com",
    "m.youtube.com",
    "music.youtube.com",
    "youtu.be",
    "www.youtube.com",
    "www.youtu.be",
    "youtube-nocookie.com",
    "www.youtube-nocookie.com",
}

AUDIO_SUFFIXES = (".mp3", ".m4a", ".opus", ".ogg", ".oga", ".flac", ".wav", ".webm")

_PROGRESS = re.compile(r"\[download\]\s+([\d.]+)%")
_DESTINATION = re.compile(r"\[ExtractAudio\]\s+Destination:\s+(.+)$")
_MERGING = re.compile(r"\[Merger\]|\[ffmpeg\]")


class YoutubeError(RuntimeError):
    """Понятная пользователю ошибка загрузки."""


_VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{6,20}$")


def _extract_video_id(parsed) -> str:
    """Возвращает ID видео из YouTube URL или пустую строку."""
    host = (parsed.hostname or "").lower().rstrip(".")
    path = parsed.path or ""
    query = {key: values[0] for key, values in parse_qs(parsed.query).items() if values}

    if host in ("youtu.be", "www.youtu.be"):
        candidate = path.strip("/").split("/")[0]
        return candidate if _VIDEO_ID.match(candidate or "") else ""

    video_id = (query.get("v") or "").strip()
    if _VIDEO_ID.match(video_id):
        return video_id

    parts = [part for part in path.split("/") if part]
    if len(parts) >= 2 and parts[0] in ("shorts", "live", "embed", "v"):
        candidate = parts[1].strip()
        if _VIDEO_ID.match(candidate):
            return candidate
    return ""


def validate_url(url: str) -> str:
    """Проверяет ссылку на YouTube и возвращает нормализованный URL.

    Возвращает канонический URL одного видео, либо URL плейлиста.
    Для ссылки на видео из плейлиста (есть и ``v=``, и ``list=``) берём
    только видео — это безопасный дефолт и фикс бага с ``list``-ссылками.
    """
    value, _kind = validate_target(url)
    return value


def validate_target(url: str) -> tuple[str, str]:
    """Как validate_url, но также возвращает тип: ``video`` или ``playlist``."""
    value = (url or "").strip()
    if not value:
        raise YoutubeError("Вставьте ссылку на видео YouTube")
    if len(value) > 2048:
        raise YoutubeError("Слишком длинная ссылка")
    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https"):
        raise YoutubeError("Ссылка должна начинаться с http:// или https://")
    host = (parsed.hostname or "").lower().rstrip(".")
    if host not in ALLOWED_HOSTS:
        raise YoutubeError("Поддерживаются только ссылки на YouTube")

    video_id = _extract_video_id(parsed)
    if video_id:
        # Канонический watch-URL без list/index/radio-параметров: так yt-dlp
        # скачивает ровно одно видео даже когда ссылка скопирована из плейлиста.
        return f"https://www.youtube.com/watch?v={video_id}", "video"

    query = parse_qs(parsed.query)
    list_id = ((query.get("list") or [""])[0] or "").strip()
    path = (parsed.path or "").lower()
    if list_id and ("/playlist" in path or "list=" in (parsed.query or "")):
        # Плейлист без конкретного видео.
        safe_list = re.sub(r"[^A-Za-z0-9_-]", "", list_id)[:120]
        if not safe_list:
            raise YoutubeError("В ссылке плейлиста нет идентификатора")
        return f"https://www.youtube.com/playlist?list={safe_list}", "playlist"

    if "playlist" in path:
        raise YoutubeError("В ссылке плейлиста нет идентификатора")
    raise YoutubeError("В ссылке нет идентификатора видео YouTube")


def _command() -> list[str]:
    """Возвращает команду запуска yt-dlp или понятную ошибку."""
    executable = shutil.which("yt-dlp")
    if executable:
        return [executable]
    try:
        import yt_dlp  # noqa: F401
    except Exception as exc:  # pragma: no cover - зависит от окружения
        raise YoutubeError(
            "yt-dlp не установлен. Установите его: "
            "python3 -m pip install --user yt-dlp (или пакет yt-dlp в системе)"
        ) from exc
    return [sys.executable, "-m", "yt_dlp"]


def available() -> bool:
    try:
        _command()
        return True
    except YoutubeError:
        return False


def _safe_name(name: str) -> str:
    """Имя файла без путей, но с сохранением кириллицы."""
    value = os.path.basename((name or "").replace("\\", "/")).strip()
    value = re.sub(r"[\x00-\x1f<>:\"/\\|?*]", "_", value)
    value = value.strip(" .")
    return value or "youtube-audio"


def _collect_audio_files(out_dir: Path) -> list[Path]:
    files = [
        path for path in out_dir.iterdir()
        if path.is_file() and path.suffix.lower() in AUDIO_SUFFIXES
    ]
    files.sort(key=lambda path: path.stat().st_mtime)
    return files



def download_audio(url: str, out_dir: Path, on_progress=None, max_playlist_items: int = 50) -> list[Path]:
    """Скачивает аудио с YouTube (одно видео или плейлист) в mp3."""
    value, kind = validate_target(url)
    out_dir.mkdir(parents=True, exist_ok=True)
    template = str(out_dir / "%(title).150B [%(id)s].%(ext)s")
    cmd = _command() + [
        "--newline",
        "--no-warnings",
        "--ignore-errors",
        "--retries", "10",
        "--fragment-retries", "10",
        "--file-access-retries", "3",
        "--extractor-retries", "3",
        "--socket-timeout", "30",
        "--retry-sleep", "fragment:exp=1:20",
        "--extract-audio",
        "--audio-format", "mp3",
        "--audio-quality", "0",
        "--embed-metadata",
        "--max-filesize", "250M",
        "--output", template,
    ]
    if kind == "playlist":
        cmd += ["--yes-playlist", "--playlist-end", str(max(1, int(max_playlist_items)))]
    else:
        cmd += ["--no-playlist"]
    cmd.append(value)
    return _run_download(cmd, kind, out_dir, on_progress, _collect_audio_files)


def _collect_video_files(out_dir: Path) -> list[Path]:
    files = [
        path for path in out_dir.iterdir()
        if path.is_file() and path.suffix.lower() in (".mp4", ".webm", ".mkv", ".mov")
    ]
    files.sort(key=lambda path: path.stat().st_mtime)
    return files


def download_video(url: str, out_dir: Path, on_progress=None) -> list[Path]:
    """Скачивает одно видео с YouTube в MP4 (H.264/AAC, до 720p)."""
    value, kind = validate_target(url)
    if kind == "playlist":
        raise YoutubeError("Плейлисты для видео не поддерживаются. Вставьте ссылку на одно видео.")
    out_dir.mkdir(parents=True, exist_ok=True)
    template = str(out_dir / "%(title).150B [%(id)s].%(ext)s")
    cmd = _command() + [
        "--newline",
        "--no-warnings",
        "--no-playlist",
        "--retries", "10",
        "--fragment-retries", "10",
        "--file-access-retries", "3",
        "--extractor-retries", "3",
        "--socket-timeout", "30",
        "--retry-sleep", "fragment:exp=1:20",
        "--concurrent-fragments", "1",
        "-f", "bv*[height<=720][ext=mp4]+ba[ext=m4a]/b[height<=720][ext=mp4]/bv*[height<=720]+ba/b[height<=720]/best",
        "--merge-output-format", "mp4",
        "--max-filesize", "2048M",
        "--output", template,
        value,
    ]
    return _run_download(cmd, kind, out_dir, on_progress, _collect_video_files)


def video_metadata(path: Path) -> dict[str, Any]:
    """Читает понятное название и длительность скачанного трека."""
    title = re.sub(r"\s*\[[A-Za-z0-9_-]{6,20}\]$", "", path.stem).strip()
    title = re.sub(r"\s*\(\d+\)$", "", title).strip() or path.stem
    duration = 0.0
    ffprobe = shutil.which("ffprobe")
    if ffprobe:
        try:
            output = subprocess.run(
                [ffprobe, "-v", "error", "-show_entries", "format=duration",
                 "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
                capture_output=True, text=True, timeout=20, check=True,
            )
            duration = float((output.stdout or "").strip() or 0)
        except (OSError, subprocess.SubprocessError, ValueError):
            pass
    return {"title": title, "duration": duration}


def _run_download(cmd: list[str], kind: str, out_dir: Path, on_progress, collect) -> list[Path]:
    def report(status: str, percent: float, detail: str = "") -> None:
        if on_progress is not None:
            try:
                on_progress(status, max(0.0, min(100.0, percent)), detail)
            except Exception:
                pass

    report("downloading", 0, "Получаем информацию о треке…")
    try:
        process = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
    except OSError as exc:
        raise YoutubeError(f"Не удалось запустить yt-dlp: {exc}") from exc

    tail: list[str] = []
    current_item = 0
    total_items = 1
    item_re = re.compile(r"Downloading item\s+(\d+)\s+of\s+(\d+)", re.IGNORECASE)
    assert process.stdout is not None
    for raw_line in process.stdout:
        line = raw_line.strip()
        if not line:
            continue
        tail.append(line)
        if len(tail) > 40:
            tail.pop(0)
        item_match = item_re.search(line)
        if item_match:
            try:
                current_item = int(item_match.group(1))
                total_items = max(total_items, int(item_match.group(2)))
            except ValueError:
                pass
            report("downloading", (max(current_item - 1, 0) / max(total_items, 1)) * 90,
                   f"Плейлист: элемент {current_item} из {total_items}…")
            continue
        match = _PROGRESS.search(line)
        if match:
            try:
                item_percent = float(match.group(1))
            except ValueError:
                item_percent = 0.0
            overall = ((max(current_item - 1, 0) + item_percent / 100.0) / max(total_items, 1)) * 90
            detail = f"Скачивание… {item_percent:.0f}%"
            if total_items > 1:
                detail = f"Скачивание: элемент {max(current_item, 1)} из {total_items} ({item_percent:.0f}%)"
            report("downloading", overall, detail)
            continue
        if _DESTINATION.search(line):
            report("converting", 92, "Конвертируем файл…")
            continue
        if _MERGING.search(line):
            report("converting", 95, "Обрабатываем файл…")

    code = process.wait()
    files = collect(out_dir)
    if not files:
        detail = " / ".join(tail[-4:]) or f"код {code}"
        raise YoutubeError("yt-dlp не смог скачать файл: " + detail[:400])
    if code != 0 and kind != "playlist":
        detail = " / ".join(tail[-4:]) or f"код {code}"
        raise YoutubeError("yt-dlp завершился с ошибкой: " + detail[:400])
    report("converting", 98, f"Готово файлов: {len(files)}. Подготавливаем…")
    return files


def unique_destination(directory: Path, filename: str) -> Path:
    """Свободное имя в папке (name.mp4, name (2).mp4, ...)."""
    safe = _safe_name(filename)
    target = directory / safe
    if not target.exists():
        return target
    stem = target.stem
    suffix = target.suffix
    counter = 2
    while True:
        candidate = directory / f"{stem} ({counter}){suffix}"
        if not candidate.exists():
            return candidate
        counter += 1
