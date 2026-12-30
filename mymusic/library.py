"""Сканирование фонотеки: теги, обложки, аудиопризнаки."""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable, Iterable

from . import config, db, features


class ScanError(Exception):
    pass


def _ffprobe(path: str) -> dict:
    cmd = [
        "ffprobe", "-v", "error", "-print_format", "json",
        "-show_format", "-show_streams", path,
    ]
    proc = subprocess.run(cmd, capture_output=True)
    if proc.returncode != 0:
        raise ScanError(proc.stderr.decode("utf-8", "replace")[:300])
    return json.loads(proc.stdout or b"{}")


def _tags(data: dict) -> dict[str, str]:
    raw = (data.get("format") or {}).get("tags") or {}
    return {str(k).lower(): str(v) for k, v in raw.items()}


def _first(tags: dict[str, str], *names: str) -> str:
    for name in names:
        value = tags.get(name)
        if value:
            return value.strip()
    return ""


# Имена скачанных файлов часто выглядят так:
#   "Виктор Цой - Кукушка [dQw4w9WgXcQ].mp3"
#   "MONTAGEM BRAVO - MC TALIBÃ - ZXKAI (Super Slowed).mp3"
#   "Настоящий артист - Название (Official Music Video).mp3"
# Ниже — аккуратные эвристики, чтобы достать исполнителя и название без тегов.

_YOUTUBE_ID = re.compile(r"\s*\[[A-Za-z0-9_-]{11}\]\s*$")
_LEADING_TRACK = re.compile(r"^\s*\d{1,3}\s*[.)]\s+")
_NOISE_TAG = re.compile(
    r"[\(\[]\s*(?:official\s*)?(?:music\s*)?"
    r"(?:video|audio|mv|visualizer|lyric\s*video|lyrics?|clip\s*officiel)"
    r"(?:[^)\]]*)?[\)\]]",
    re.I,
)

_VERSION_WORDS = (
    r"(?:ultra\s+|super\s+|over\s+|hyper\s+)?"
    r"(?:slowed|reverb|sped\s*up|speed\s*up|extended|hardtekk|"
    r"tiktok(?:\s+(?:version|vers))?|vers(?:ion)?|edit(?:\s+version)?|"
    r"remix|instrumental|visualizer)"
)
_PURE_VERSION = re.compile(
    r"^[\(\[]?\s*" + _VERSION_WORDS +
    r"(?:\s*(?:&|\+|and|,|/)\s*" + _VERSION_WORDS + r")*\s*[\)\]]?$",
    re.I,
)
_TITLE_MARK = re.compile(
    r"\b(?:montagem|mtg|funk|tekk|phonk|hardtekk|brazilian|automotivo|batida|"
    r"tamborz[aã]o|mega|song|theme|soundtrack|remix|slowed|sped\s*up|extended|"
    r"instrumental|version|vers|edit|visualizer|tiktok)\b",
    re.I,
)
_ARTIST_DJ = re.compile(r"^(?:DJ|MC)\b", re.I)
_ARTIST_DESCRIPTOR = re.compile(
    r"\s*\[[^\]]*(?:phonk|dance|remix|slowed|edit|version|audio|video|lyrics)[^\]]*\]\s*$",
    re.I,
)
# "КИНО - Виктор Цой - Лето" -> исполнитель КИНО, название «Лето».
_ARTIST_ALIASES = {
    "кино": ("виктор цой", "kino"),
    "kino": ("виктор цой", "кино"),
}


def _base_name(stem: str) -> str:
    name = unicodedata.normalize("NFKC", stem)
    name = _YOUTUBE_ID.sub("", name)
    name = _NOISE_TAG.sub(" ", name)
    name = re.sub(r"\.(?:wmv|mp4|webm|m4v)$", "", name, flags=re.I)
    name = name.replace("_", " ")
    name = name.replace("|", " · ").replace("⧸", " / ").replace("/", " / ")
    name = _LEADING_TRACK.sub("", name)
    name = re.sub(r"\s+", " ", name)
    return name.strip(" -–—·:") or stem


def _clean_title(stem: str) -> str:
    return _base_name(stem)


def _split_segments(name: str) -> list[str]:
    """Делит строку по « - » на верхнем уровне, не трогая скобки."""
    parts: list[str] = []
    depth = 0
    start = 0
    for i, char in enumerate(name):
        if char in "([":
            depth += 1
        elif char in ")]":
            depth = max(0, depth - 1)
        elif (depth == 0 and char in "-–—"
              and i > 0 and i + 1 < len(name)
              and name[i - 1].isspace() and name[i + 1].isspace()):
            parts.append(name[start:i].strip())
            start = i + 1
    parts.append(name[start:].strip())
    return [part for part in parts if part]


_CYRILLIC = re.compile(r"[А-Яа-яЁё]")
_ARTIST_CANON = {
    "kino": "Кино",
    # «Кино» и «Виктор Цой» — одна дискография: не плодим дубли артистов.
    "виктор цой": "Кино",
    'виктор цой "кино"': "Кино",
    "виктор цой и группа кино": "Кино",
    "кино и виктор цой": "Кино",
    "кино / виктор цой": "Кино",
}
# Служебные папки не стоит показывать как название альбома.
_GENERIC_FOLDERS = {"mymusic", "music", "музыка", "downloads", "загрузки", "audio", "tracks"}


def _clean_artist(value: str) -> str:
    value = _ARTIST_DESCRIPTOR.sub("", value).strip(" -–—·:")
    # «КИНО», «Кино», «кино» — один и тот же исполнитель.
    letters = [char for char in value if char.isalpha()]
    if letters and _CYRILLIC.search(value) and (
        all(char.isupper() for char in letters) or all(char.islower() for char in letters)
    ):
        value = value.title()
    return _ARTIST_CANON.get(value.casefold(), value)


def _parse_filename(stem: str) -> tuple[str, str]:
    """Возвращает (исполнитель, название) из имени файла. Артист может быть пустым."""
    name = _base_name(stem)
    segments = _split_segments(name)

    core: list[str] = []
    versions: list[str] = []
    for segment in segments:
        if _PURE_VERSION.match(segment):
            versions.append(re.sub(r"\s+", " ", segment.strip(" ()[]")).strip())
        else:
            core.append(segment)

    # "КИНО · Стук · 16 9" — разделитель-палочка вместо дефиса.
    if len(core) == 1 and " · " in core[0]:
        parts = [part.strip() for part in core[0].split(" · ") if part.strip()]
        if len(parts) >= 2 and len(parts[0]) <= 24 and not _TITLE_MARK.search(parts[0]):
            core = [parts[0], " · ".join(parts[1:])]

    if not core:
        return "", name.strip()
    if len(core) == 1:
        artist, title = "", core[0]
    else:
        first, second = core[0], core[1]
        if _TITLE_MARK.search(first) and not _TITLE_MARK.search(second):
            artist, title = " - ".join(core[1:]), first
        elif _TITLE_MARK.search(second) and not _TITLE_MARK.search(first):
            artist, title = first, " - ".join(core[1:])
        elif first[:1] in "\"'«“":
            # «Мама, мы все тяжело больны» - Кино
            artist, title = second, " - ".join([first, *core[2:]])
        elif _ARTIST_DJ.match(first) or re.search(r",|&|\bx\b|\bfeat\.?\b|\bft\.?\b|\bvs\.?\b|\bpres\.?\b", first, re.I):
            artist, title = first, " - ".join(core[1:])
        elif re.search(r"\bfeat\.?\b|\bft\.?\b|\bvs\.?\b|\bpres\.?\b", second, re.I) and not re.search(r"\bfeat\.?\b|\bft\.?\b|\bvs\.?\b|\bpres\.?\b", first, re.I):
            # "Burito feat. Ёлка - Ты знаешь" => артист слева
            artist, title = first, " - ".join(core[1:])
        elif len(first) > 34 and len(second) <= 24:
            artist, title = second, " - ".join([first, *core[2:]])
        elif re.search(r"[.!?]\s", first) or first.endswith((".", "!", "?")):
            artist, title = second, " - ".join([first, *core[2:]])
        else:
            artist, title = first, " - ".join(core[1:])

    # Убираем дублирующее «Виктор Цой - » у группы «Кино».
    if artist and title:
        for alias in _ARTIST_ALIASES.get(artist.casefold(), ()):
            match = re.match(r"^" + re.escape(alias) + r"\s+[-–—]\s+(.+)$", title, re.I)
            if match:
                title = match.group(1).strip()
                break

    # «Bezdelnik 2 / Кино - Бездельник 2» -> «Бездельник 2» (оставляем кириллицу).
    bilingual = re.match(r"^(.*?)\s+/\s+.*?[-–—]\s+(.+)$", title)
    if bilingual:
        left, right = bilingual.group(1).strip(), bilingual.group(2).strip()
        if _CYRILLIC.search(left) and not _CYRILLIC.search(right):
            title = left
        elif _CYRILLIC.search(right) and not _CYRILLIC.search(left):
            title = right

    if versions:
        suffix = " ".join(f"({version})" for version in versions)
        title = f"{title} {suffix}"

    return _clean_artist(artist), title.strip(" -–—·:")


def _stat_key(path: Path) -> tuple[float, int]:
    st = path.stat()
    return st.st_mtime, st.st_size


def _save_cover(raw: bytes) -> str:
    digest = hashlib.sha1(raw).hexdigest()[:20]
    sub = digest[:2]
    target = config.COVER_DIR / sub / f"{digest}.jpg"
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
    return f"{sub}/{digest}.jpg"


def _extract_cover(path: Path, has_attached: bool) -> str:
    if has_attached:
        cmd = [
            "ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(path),
            "-map", "0:v:0", "-frames:v", "1",
            "-vf", "scale='min(700,iw)':-2", "-q:v", "3",
            "-f", "image2", "-c:v", "mjpeg", "-",
        ]
        proc = subprocess.run(cmd, capture_output=True)
        if proc.returncode == 0 and proc.stdout:
            return _save_cover(proc.stdout)

    for name in ("cover.jpg", "cover.jpeg", "cover.png", "folder.jpg",
                 "folder.jpeg", "folder.png", "front.jpg", "front.png"):
        candidate = path.parent / name
        if candidate.is_file():
            try:
                return _save_cover(candidate.read_bytes())
            except OSError:
                break
    return ""


def iter_audio_files(root: Path) -> Iterable[Path]:
    if not root.exists():
        return
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
        for filename in sorted(filenames):
            if filename.startswith("."):
                continue
            path = Path(dirpath) / filename
            if path.suffix.lower() in config.AUDIO_EXTENSIONS:
                yield path


def probe_track(path: Path) -> dict[str, Any]:
    data = _ffprobe(str(path))
    tags = _tags(data)
    fmt = data.get("format") or {}
    streams = data.get("streams") or []

    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if audio is None:
        raise ScanError("нет аудиопотока")

    duration = 0.0
    for value in (fmt.get("duration"), audio.get("duration")):
        try:
            duration = float(value)
            break
        except (TypeError, ValueError):
            continue

    attached = any(
        s.get("codec_type") == "video" and (s.get("disposition") or {}).get("attached_pic") == 1
        for s in streams
    )

    parsed_artist, parsed_title = _parse_filename(path.stem)

    title = _first(tags, "title")
    album = _first(tags, "album")
    artist = _first(tags, "artist", "album_artist", "albumartist", "performer")
    album_artist = _first(tags, "album_artist", "albumartist") or artist

    parent = path.parent
    if (not album and parent != config.LIBRARY_DIR
            and parent.name.casefold() not in _GENERIC_FOLDERS):
        album = parent.name
    if not artist:
        # Сначала пробуем имя файла, и только потом — структуру папок.
        artist = parsed_artist
    if not artist and parent.parent != config.LIBRARY_DIR and parent.parent != parent:
        artist = parent.parent.name
    album_artist = album_artist or artist
    if not title:
        title = parsed_title

    # Авто-исправление перепутанных полей ("Исполнитель - Название" в title,
    # имя канала YouTube в artist, одинаковые title/artist и т.п.).
    try:
        from . import metadata as _metadata
        fix = _metadata.local_fix({
            "title": title,
            "artist": artist,
            "album": album,
            "path": str(path),
        })
        if fix:
            if fix.get("artist"):
                artist = _clean_artist(fix["artist"]) or artist
            if fix.get("title"):
                title = fix["title"]
            if not album_artist or _metadata._looks_like_channel(album_artist):
                album_artist = artist
    except Exception:
        pass

    st = path.stat()
    values: dict[str, Any] = {
        "path": str(path),
        "title": title,
        "artist": artist,
        "album": album,
        "album_artist": album_artist,
        "genre": _first(tags, "genre"),
        "year": _first(tags, "date", "year")[:10],
        "track_no": _first(tags, "track", "tracknumber").split("/")[0],
        "disc_no": _first(tags, "disc", "discnumber").split("/")[0],
        "duration": round(duration, 2),
        "size": st.st_size,
        "mtime": st.st_mtime,
        "cover": _extract_cover(path, attached),
    }
    return values


def scan(
    conn,
    force: bool = False,
    progress: Callable[[dict], None] | None = None,
    workers: int | None = None,
) -> dict:
    """Инкрементальное сканирование. Возвращает статистику."""
    started = time.time()
    files = list(iter_audio_files(config.LIBRARY_DIR))
    existing = {
        row["path"]: row for row in conn.execute("SELECT * FROM tracks")
    }

    report = {"total": len(files), "added": 0, "updated": 0, "removed": 0,
              "analyzed": 0, "errors": [], "done": 0, "phase": "scan"}
    if progress:
        progress(dict(report))

    pending: list[tuple[Path, int, float]] = []

    for i, path in enumerate(files):
        key = str(path)
        row = existing.get(key)
        try:
            mtime, size = _stat_key(path)
        except OSError:
            continue
        changed = row is None or abs(row["mtime"] - mtime) > 0.001 or row["size"] != size
        if not changed and row["analyzed_at"] and not force:
            report["done"] = i + 1
            continue

        try:
            values = probe_track(path)
        except Exception as exc:  # noqa: BLE001
            report["errors"].append(f"{path.name}: {exc}")
            report["done"] = i + 1
            continue

        if row is not None:
            report["updated"] += 1
        else:
            report["added"] += 1

        track_id = db.upsert_track(conn, values)
        report["done"] = i + 1
        if i % 20 == 0:
            conn.commit()
            if progress:
                progress(dict(report))

        pending.append((path, track_id, values["duration"]))

    conn.commit()

    # Удаляем треки, которых больше нет на диске.
    found = {str(p) for p in files}
    for key, row in existing.items():
        if key not in found:
            conn.execute("DELETE FROM tracks WHERE id = ?", (row["id"],))
            report["removed"] += 1
    conn.commit()

    # Аудиоанализ — параллельно, запись в БД — из основного потока.
    if pending:
        report["phase"] = "analyze"
        if progress:
            progress(dict(report))
        workers = workers or int(os.environ.get("MYMUSIC_WORKERS", "0")) or min(4, os.cpu_count() or 2)
        done = 0
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            futures = {
                pool.submit(features.analyze_file, str(path), duration): (path, track_id)
                for path, track_id, duration in pending
            }
            for future in as_completed(futures):
                path, track_id = futures[future]
                done += 1
                try:
                    result = future.result()
                except Exception as exc:  # noqa: BLE001
                    report["errors"].append(f"{path.name}: {exc}")
                else:
                    conn.execute(
                        "UPDATE tracks SET bpm=?, energy=?, danceability=?, valence=?, "
                        "brightness=?, flux=?, loudness=?, key_index=?, key_mode=?, "
                        "features=?, analyzed_at=? WHERE id=?",
                        (result["bpm"], result["energy"], result["danceability"],
                         result["valence"], result["brightness"], result["flux"],
                         result["loudness"], result["key_index"], result["key_mode"],
                         result["features"], time.time(), track_id),
                    )
                    report["analyzed"] += 1
                if done % 5 == 0:
                    conn.commit()
                    if progress:
                        report["done"] = done
                        progress(dict(report))
        conn.commit()

    report["phase"] = "done"
    report["done"] = report["total"]
    report["seconds"] = round(time.time() - started, 1)
    if progress:
        progress(dict(report))
    return report
