"""HTTP-сервер: JSON API + раздача интерфейса и аудио."""
from __future__ import annotations

import json
import mimetypes
import os
import re
import secrets
import shutil
import sqlite3
import tempfile
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

from . import accounts, config, db, features, library, recommend, youtubedl

mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("image/svg+xml", ".svg")
mimetypes.add_type("audio/mpeg", ".mp3")
mimetypes.add_type("audio/flac", ".flac")
mimetypes.add_type("audio/ogg", ".ogg")
mimetypes.add_type("audio/opus", ".opus")
mimetypes.add_type("audio/mp4", ".m4a")
mimetypes.add_type("audio/wav", ".wav")

SCAN_STATE: dict = {
    "running": False,
    "phase": "idle",
    "total": 0,
    "done": 0,
    "analyzed": 0,
    "added": 0,
    "removed": 0,
    "errors": [],
    "started_at": None,
    "finished_at": None,
    "seconds": 0,
}
SCAN_LOCK = threading.Lock()

# Одна загрузка с YouTube за раз: не забиваем канал и не плодим параллельные
# ffmpeg-процессы на слабом железе. YOUTUBE_LOCK защищает состояние заданий,
# YOUTUBE_RUN_LOCK сериализует сами запуски yt-dlp.
YOUTUBE_LOCK = threading.Lock()
YOUTUBE_RUN_LOCK = threading.Lock()
YOUTUBE_JOB: dict = {}
YOUTUBE_VIDEO_JOB: dict = {}
# Загрузки «на устройство»: user_id -> job. Файл живёт на сервере недолго —
# только пока клиент его не забрал.
YOUTUBE_DEVICE_JOBS: dict = {}
YOUTUBE_VIDEO_DEVICE_JOBS: dict = {}
YOUTUBE_DEVICE_TTL = 60 * 60
YOUTUBE_ACTIVE = ("queued", "downloading", "converting", "importing", "scanning")


def youtube_job_public(job: dict) -> dict:
    return {
        "id": job.get("id", ""),
        "status": job.get("status", "idle"),
        "progress": job.get("progress", 0),
        "detail": job.get("detail", ""),
        "error": job.get("error", ""),
        "title": job.get("title", ""),
        "url": job.get("url", ""),
        "created_at": job.get("created_at"),
        "finished_at": job.get("finished_at"),
    }


def youtube_device_job_public(job: dict, *, video: bool = False) -> dict:
    data = youtube_job_public(job)
    data["filename"] = job.get("filename", "")
    data["size"] = job.get("size", 0)
    prefix = "/api/youtube/video/device" if video else "/api/youtube/device"
    data["download_url"] = (
        f"{prefix}/{job['id']}/file"
        if job.get("status") == "ready" and job.get("id") else ""
    )
    return data


def _youtube_update(job: dict, **fields) -> None:
    with YOUTUBE_LOCK:
        job.update(fields)


def _youtube_work(job: dict, url: str) -> None:
    job_dir = config.DATA_DIR / "ytdl" / job["id"]
    try:
        def on_progress(status: str, percent: float, detail: str) -> None:
            _youtube_update(job, status=status, progress=round(percent, 1),
                            detail=detail)

        with YOUTUBE_RUN_LOCK:
            files = youtubedl.download_audio(url, job_dir, on_progress)
        _youtube_update(job, status="importing", progress=99,
                        detail=f"Добавляем в фонотеку ({len(files)} файл(ов))…")
        config.LIBRARY_DIR.mkdir(parents=True, exist_ok=True)
        moved = 0
        last_name = ""
        for audio in files:
            destination = youtubedl.unique_destination(config.LIBRARY_DIR, audio.name)
            shutil.move(str(audio), str(destination))
            moved += 1
            last_name = destination.stem
        _youtube_update(job, status="scanning", progress=100,
                        detail="Обновляем фонотеку…",
                        title=last_name if moved == 1 else f"{moved} треков")
        start_scan()
        detail = "Трек добавлен в фонотеку" if moved == 1 else f"Добавлено треков: {moved}"
        _youtube_update(job, status="done", finished_at=time.time(), detail=detail)
    except Exception as exc:  # noqa: BLE001 — текст ошибки уходит в интерфейс
        _youtube_update(job, status="error", finished_at=time.time(),
                        error=str(exc)[:600] or "Не удалось скачать видео")
    finally:
        shutil.rmtree(job_dir, ignore_errors=True)


def _video_work(job: dict, url: str) -> None:
    job_dir = config.DATA_DIR / "ytdl-video" / job["id"]
    try:
        def on_progress(status: str, percent: float, detail: str) -> None:
            _youtube_update(job, status=status, progress=round(percent, 1), detail=detail)

        with YOUTUBE_RUN_LOCK:
            files = youtubedl.download_video(url, job_dir, on_progress)
        _youtube_update(job, status="importing", progress=99, detail="Сохраняем видео…")
        config.VIDEO_DIR.mkdir(parents=True, exist_ok=True)
        moved = 0
        last_name = ""
        for video in files:
            destination = youtubedl.unique_destination(config.VIDEO_DIR, video.name)
            shutil.move(str(video), str(destination))
            moved += 1
            meta = youtubedl.video_metadata(destination)
            last_name = meta["title"]
            with db.connect() as conn:
                db.upsert_video(conn, {
                    "path": str(destination),
                    "title": meta["title"],
                    "channel": "",
                    "source_url": url,
                    "duration": meta["duration"],
                    "size": destination.stat().st_size,
                    "mtime": destination.stat().st_mtime,
                    "thumbnail": "",
                })
                conn.commit()
        detail = "Видео добавлено" if moved == 1 else f"Добавлено видео: {moved}"
        _youtube_update(job, status="done", finished_at=time.time(), detail=detail,
                        title=last_name if moved == 1 else f"{moved} видео")
    except Exception as exc:
        _youtube_update(job, status="error", finished_at=time.time(),
                        error=str(exc)[:600] or "Не удалось скачать видео")
    finally:
        shutil.rmtree(job_dir, ignore_errors=True)


def _youtube_device_work(job: dict, url: str) -> None:
    """Скачивает аудио во временную папку и ждёт, пока клиент его заберёт."""
    job_dir = config.DATA_DIR / "ytdl-device" / str(job["id"])
    try:
        def on_progress(status: str, percent: float, detail: str) -> None:
            _youtube_update(job, status=status, progress=round(percent, 1),
                            detail=detail)

        with YOUTUBE_RUN_LOCK:
            files = youtubedl.download_audio(url, job_dir, on_progress)
        if len(files) == 1:
            result = files[0]
        else:
            # Несколько файлов (плейлист) упаковываем в ZIP для одной загрузки.
            import zipfile
            result = job_dir / "youtube-playlist.zip"
            _youtube_update(job, status="converting", progress=99,
                            detail=f"Упаковываем {len(files)} треков…")
            with zipfile.ZipFile(result, "w", compression=zipfile.ZIP_STORED) as zf:
                for audio in files:
                    zf.write(audio, arcname=audio.name)
            # Исходные mp3 больше не нужны.
            for audio in files:
                try:
                    audio.unlink()
                except OSError:
                    pass
        detail = "Готово — сохраняем файл на устройство"
        if len(files) > 1:
            detail = f"Готово — сохраняем ZIP ({len(files)} треков) на устройство"
        _youtube_update(
            job, status="ready", progress=100, filename=result.name,
            size=result.stat().st_size, finished_at=time.time(), detail=detail,
        )
    except Exception as exc:  # noqa: BLE001 — текст ошибки уходит в интерфейс
        _youtube_update(job, status="error", finished_at=time.time(),
                        error=str(exc)[:600] or "Не удалось скачать видео")
        shutil.rmtree(job_dir, ignore_errors=True)


def _youtube_video_device_work(job: dict, url: str) -> None:
    job_dir = config.DATA_DIR / "ytdl-video-device" / str(job["id"])
    try:
        def on_progress(status: str, percent: float, detail: str) -> None:
            _youtube_update(job, status=status, progress=round(percent, 1), detail=detail)

        with YOUTUBE_RUN_LOCK:
            files = youtubedl.download_video(url, job_dir, on_progress)
        if not files:
            raise RuntimeError("yt-dlp не вернул видеофайл")
        result = files[0]
        _youtube_update(job, status="ready", progress=100, filename=result.name,
                        size=result.stat().st_size, finished_at=time.time(),
                        detail="Готово — сохраняем видео на устройство",
                        title=result.stem)
    except Exception as exc:
        _youtube_update(job, status="error", finished_at=time.time(),
                        error=str(exc)[:600] or "Не удалось скачать видео")
        shutil.rmtree(job_dir, ignore_errors=True)


def _youtube_device_cleanup() -> None:
    """Удаляет старые задания и невостребованные файлы."""
    now = time.time()
    expired: list[dict] = []
    with YOUTUBE_LOCK:
        for store, kind in ((YOUTUBE_DEVICE_JOBS, "audio"),
                            (YOUTUBE_VIDEO_DEVICE_JOBS, "video")):
            for user_id, job in list(store.items()):
                if job.get("status") in YOUTUBE_ACTIVE:
                    continue
                finished = float(job.get("finished_at") or job.get("created_at") or now)
                if now - finished > YOUTUBE_DEVICE_TTL:
                    job["kind"] = kind
                    expired.append(job)
                    store.pop(user_id, None)
    for job in expired:
        folder = "ytdl-video-device" if job.get("kind") == "video" else "ytdl-device"
        shutil.rmtree(
            config.DATA_DIR / folder / str(job.get("id")),
            ignore_errors=True,
        )


def _scan_progress(report: dict) -> None:
    with SCAN_LOCK:
        for key in ("phase", "total", "done", "analyzed", "added", "removed", "errors"):
            if key in report:
                SCAN_STATE[key] = report[key]


def start_scan(force: bool = False) -> bool:
    with SCAN_LOCK:
        if SCAN_STATE["running"]:
            return False
        SCAN_STATE.update(running=True, phase="scan", started_at=time.time(),
                          finished_at=None, errors=[], analyzed=0, added=0,
                          removed=0, total=0, done=0)
    config.ensure_dirs()

    def work() -> None:
        conn = db.connect()
        try:
            report = library.scan(conn, force=force, progress=_scan_progress)
            with SCAN_LOCK:
                SCAN_STATE["seconds"] = report.get("seconds", 0)
        except Exception as exc:  # noqa: BLE001
            with SCAN_LOCK:
                SCAN_STATE["errors"].append(str(exc))
        finally:
            conn.close()
            with SCAN_LOCK:
                SCAN_STATE["running"] = False
                SCAN_STATE["phase"] = "done"
                SCAN_STATE["finished_at"] = time.time()

    threading.Thread(target=work, name="scan", daemon=True).start()
    return True


def serialize(row) -> dict:
    data = db.public(row)
    data.pop("cover", None)
    data["cover_url"] = f"/api/cover/{row['cover']}" if row["cover"] else ""
    data["audio_url"] = f"/api/audio/{row['id']}"
    data["key"] = features.key_name(row["key_index"], row["key_mode"])
    data["track_no"] = row["track_no"]
    # Нужны Android-приложению, чтобы сохранить трек на телефон и потом
    # отдавать его локальным сервером без обращения к этой машине.
    data["ext"] = Path(row["path"]).suffix.lower().lstrip(".")
    data["file_size"] = int(row["size"] or 0)
    return data


def summarize(row) -> dict:
    return {
        "id": int(row["id"]),
        "title": row["title"],
        "artist": row["artist"],
        "album": row["album"],
        "duration": row["duration"],
        "cover_url": f"/api/cover/{row['cover']}" if row["cover"] else "",
        "audio_url": f"/api/audio/{row['id']}",
        "liked": bool(row["liked"]),
    }


class Api:
    def __init__(self, conn, user):
        self.conn = conn
        self.user = user
        self.user_id = int(user["id"])
        self.rows = db.user_rows(conn, self.user_id)
        self.by_id = {int(r["id"]): r for r in self.rows}
        self.reputation = {
            int(r["id"]): recommend.track_reputation(r) for r in self.rows
        }

    def tracks(self, ids) -> list[dict]:
        return [serialize(self.by_id[i]) for i in ids if i in self.by_id]

    def collection_payload(self, collection: dict, limit_tracks: int | None = None) -> dict:
        ids = collection.get("track_ids", [])
        covers = []
        for tid in ids:
            row = self.by_id.get(tid)
            if row and row["cover"] and row["cover"] not in covers:
                covers.append(row["cover"])
            if len(covers) >= 4:
                break
        return {
            "key": collection["key"],
            "title": collection["title"],
            "description": collection["description"],
            "count": collection.get("count", len(ids)),
            "covers": [f"/api/cover/{c}" for c in covers],
            "track_ids": ids if limit_tracks is None else ids[:limit_tracks],
        }

    def bootstrap(self) -> dict:
        rows = self.rows
        analyzed = [r for r in rows if r["features"]]
        recent = sorted(rows, key=lambda r: r["added_at"] or 0, reverse=True)[:12]
        liked = [r for r in rows if r["liked"]]
        recently_played = sorted(
            [r for r in rows if r["last_played"]], key=lambda r: r["last_played"], reverse=True
        )[:10]

        artist_groups: dict[str, list] = {}
        for row in rows:
            name = (row["artist"] or "Неизвестный исполнитель").strip()
            artist_groups.setdefault(name, []).append(row)
        artists = []
        for name, items in sorted(artist_groups.items(), key=lambda kv: len(kv[1]), reverse=True)[:12]:
            cover = next((r["cover"] for r in items if r["cover"]), "")
            artists.append({
                "name": name,
                "count": len(items),
                "cover_url": f"/api/cover/{cover}" if cover else "",
            })

        # Каждый запуск/обновление главной получает новый seed: подборки
        # по настроению собираются по-новому, а превью и открытая подборка
        # совпадают, потому что клиент передаёт этот же seed в /api/collection.
        collection_seed = secrets.randbelow(2 ** 31 - 2) + 1
        collections = [recommend.new_collection(rows)]
        collections.extend(recommend.auto_collections(rows, seed=collection_seed))
        genres = recommend.genre_collections(rows)

        return {
            "library": str(config.LIBRARY_DIR),
            "tracks_count": len(rows),
            "analyzed_count": len(analyzed),
            "liked_count": len(liked),
            "liked_seconds": round(sum(float(r["duration"] or 0) for r in liked), 1),
            "user": accounts.public_user(self.user),
            "scan": dict(SCAN_STATE),
            "collections": [self.collection_payload(c, 4) for c in collections],
            "collection_seed": collection_seed,
            "genres": [self.collection_payload(c, 4) for c in genres[:8]],
            "recent": [serialize(r) for r in recent],
            "artists": artists,
            "liked_ids": [int(r["id"]) for r in liked],
            "disliked_ids": [int(r["id"]) for r in rows if r["disliked"]],
            "continuation": (
                [summarize(r) for r in recently_played] or [summarize(r) for r in recent[:6]]
            ),
        }

    def wave(self, seed_param: str, exclude: set[int], limit: int,
             exclude_artists: list[str] | None = None,
             exclude_genres: list[str] | None = None) -> dict:
        seeds: list[int] = []
        seed_weights: list[float] | None = None
        if seed_param:
            for chunk in re.split(r"[,\s]+", seed_param):
                if chunk.isdigit():
                    seeds.append(int(chunk))
        if not seeds:
            liked_rows = [r for r in self.rows if r["liked"]]
            played = sorted(
                [r for r in self.rows if r["last_played"]],
                key=lambda r: r["last_played"], reverse=True,
            )[:8]
            if liked_rows:
                picked = liked_rows[:20]
                seeds = [int(r["id"]) for r in picked]
                # Ранний лайк тоже участвует в семени, но с меньшим весом.
                seed_weights = [
                    0.2 + 0.8 * recommend.listen_confidence(r) for r in picked
                ]
            elif played:
                seeds = [int(r["id"]) for r in played]
                seed_weights = [
                    0.2 + 0.8 * recommend.listen_confidence(r) for r in played
                ]
            else:
                seeds = [int(r["id"]) for r in self.rows[:20]]
        if seed_weights is not None:
            pairs = [
                (s, w) for s, w in zip(seeds, seed_weights) if s in self.by_id
            ]
            seeds = [s for s, _ in pairs]
            seed_weights = [w for _, w in pairs]
        else:
            seeds = [s for s in seeds if s in self.by_id]
        if not seeds:
            return {"seed": None, "tracks": []}

        # Фильтры «не играть этого исполнителя/жанр» применяются до
        # рекомендателя, чтобы волна сразу добирала очередь без них.
        blocked_names = {
            name.strip().lower()
            for name in (exclude_artists or [])
            if name and name.strip()
        }
        blocked_genres = {
            genre.strip().lower()
            for genre in (exclude_genres or [])
            if genre and genre.strip()
        }
        if blocked_names or blocked_genres:
            for row in self.rows:
                artist = (row["artist"] or "").strip().lower()
                genres = {
                    part.strip().lower()
                    for part in re.split(r"[,;/]", row["genre"] or "")
                    if part.strip()
                }
                if artist in blocked_names or (genres & blocked_genres):
                    exclude.add(int(row["id"]))

        rec = recommend.Recommender(self.rows)
        ids = rec.wave(seeds, exclude=exclude, limit=limit,
                       reputation=self.reputation, seed_weights=seed_weights)
        if not ids:
            pool = [i for i in self.by_id if i not in exclude]
            ids = pool[:limit]
        return {
            "seed": seeds[0] if seeds else None,
            "tracks": [serialize(self.by_id[i]) for i in ids if i in self.by_id],
        }

    def wave_filters(self) -> dict:
        """Все исполнители и жанры фонотеки для фильтра волны."""
        artists: dict[str, int] = {}
        genres: dict[str, int] = {}
        for row in self.rows:
            artist = (row["artist"] or "").strip()
            if artist:
                artists[artist] = artists.get(artist, 0) + 1
            seen = set()
            for part in re.split(r"[,;/]", row["genre"] or ""):
                name = part.strip()
                key = name.lower()
                if not name or key in seen:
                    continue
                seen.add(key)
                genres[name] = genres.get(name, 0) + 1
        return {
            "artists": [
                {"name": name, "count": count}
                for name, count in sorted(
                    artists.items(), key=lambda item: (-item[1], item[0].lower()))
            ],
            "genres": [
                {"name": name, "count": count}
                for name, count in sorted(
                    genres.items(), key=lambda item: (-item[1], item[0].lower()))
            ],
        }


def _query_list(query: dict, key: str) -> list[str]:
    """Список строк из query: JSON-массив или строка через запятую.

    JSON нужен, потому что имена исполнителей могут сами содержать запятые.
    """
    raw = (query.get(key, [""])[0] or "").strip()
    if not raw:
        return []
    try:
        value = json.loads(raw)
        if isinstance(value, list):
            return [str(item).strip() for item in value if str(item).strip()]
    except (TypeError, ValueError):
        pass
    return [part.strip() for part in raw.split(",") if part.strip()]


class Handler(BaseHTTPRequestHandler):
    server_version = "MyMusic/1.0"
    protocol_version = "HTTP/1.1"

    # --- утилиты ------------------------------------------------------
    def log_message(self, fmt: str, *args) -> None:  # quieter logs
        if os.environ.get("MYMUSIC_VERBOSE"):
            super().log_message(fmt, *args)

    def send_json(self, payload, status: int = 200,
                  headers: dict[str, str] | None = None) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass

    def send_error_json(self, status: int, message: str,
                        headers: dict[str, str] | None = None) -> None:
        self.send_json({"error": message}, status, headers)

    def read_json(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or 0)
            # Разумный предел: защищает от гигантских тел запросов.
            if length < 0 or length > 64 * 1024:
                return {}
            raw = self.rfile.read(length) if length else b"{}"
            data = json.loads(raw or b"{}")
            return data if isinstance(data, dict) else {}
        except (ValueError, json.JSONDecodeError):
            return {}

    def require_admin(self, user) -> bool:
        if user is None or not bool(user["is_admin"]):
            self.send_error_json(403, "Нужны права администратора.")
            return False
        return True

    def read_raw_body(self, limit: int) -> bytes:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0:
            return b""
        if length > limit:
            raise ValueError("Слишком большой файл")
        return self.rfile.read(length)

    # --- авторизация --------------------------------------------------
    def session_user(self, conn):
        token = accounts.session_token(self.headers)
        if not token:
            return None
        return accounts.lookup_session(conn, token)

    def download_user(self, conn):
        """Пользователь по токену скачивания из Authorization: Bearer."""
        token = accounts.bearer_token(self.headers)
        if not token:
            return None
        return accounts.lookup_download_token(conn, token)

    def require_auth(self) -> None:
        self.send_error_json(
            401, "Требуется вход в аккаунт.",
            {"X-MyMusic-Auth": "required"},
        )

    def same_origin(self) -> bool:
        """Простая защита от CSRF для изменяющих запросов.

        Браузер шлёт Origin на POST. Если он есть и не совпадает с Host,
        значит запрос пришёл с чужого сайта. Desktop-прокси Origin не
        пересылает, поэтому его запросы проходят как локальные.
        """
        origin = self.headers.get("Origin")
        if not origin:
            return True
        parsed = urlparse(origin)
        return parsed.netloc == self.headers.get("Host", "")

    def auth_status(self, conn) -> None:
        user = self.session_user(conn)
        self.send_json({
            "authenticated": user is not None,
            "user": accounts.public_user(user),
            "registration_open": True,
        })

    def auth_register(self, conn, body: dict) -> None:
        if not self.same_origin():
            self.send_error_json(403, "Запрос с чужого сайта отклонён.")
            return
        ip = self.client_address[0]
        wait = accounts.check_rate_limit(f"register:{ip}")
        if wait:
            self.send_error_json(
                429, "Слишком много регистраций. Попробуйте позже.",
                {"Retry-After": str(wait)},
            )
            return
        accounts.note_failure(f"register:{ip}")
        try:
            user = accounts.create_user(
                conn, body.get("username"), body.get("password"),
                body.get("display_name"),
            )
        except accounts.AuthError as exc:
            self.send_error_json(exc.status, str(exc))
            return
        token = accounts.create_session(conn, int(user["id"]))
        conn.execute("UPDATE users SET last_login = ? WHERE id = ?",
                     (time.time(), user["id"]))
        conn.commit()
        self.send_json(
            {"ok": True, "created": True, "user": accounts.public_user(user)},
            status=201,
            headers={"Set-Cookie": accounts.set_cookie_header(token)},
        )

    def auth_login(self, conn, body: dict) -> None:
        if not self.same_origin():
            self.send_error_json(403, "Запрос с чужого сайта отклонён.")
            return
        username = str(body.get("username") or "")
        password = str(body.get("password") or "")
        ip = self.client_address[0]
        keys = (f"ip:{ip}", "user:" + username.casefold()[:64])
        wait = accounts.check_rate_limit(*keys)
        if wait:
            self.send_error_json(
                429, "Слишком много попыток входа. Попробуйте позже.",
                {"Retry-After": str(wait)},
            )
            return
        user = accounts.authenticate(conn, username, password)
        if user is None:
            accounts.note_failure(*keys)
            self.send_error_json(401, "Неверное имя или пароль.")
            return
        accounts.clear_failures(*keys)
        token = accounts.create_session(conn, int(user["id"]))
        conn.execute("UPDATE users SET last_login = ? WHERE id = ?",
                     (time.time(), user["id"]))
        conn.commit()
        self.send_json(
            {"ok": True, "user": accounts.public_user(user)},
            headers={"Set-Cookie": accounts.set_cookie_header(token)},
        )

    def auth_logout(self, conn) -> None:
        if not self.same_origin():
            self.send_error_json(403, "Запрос с чужого сайта отклонён.")
            return
        accounts.delete_session(conn, accounts.session_token(self.headers))
        conn.commit()
        self.send_json(
            {"ok": True},
            headers={"Set-Cookie": accounts.clear_cookie_header()},
        )

    # --- маршрутизация -------------------------------------------------
    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        query = parse_qs(parsed.query)

        if path.startswith("/api/"):
            # Обновление приложения доступно без входа: Android-загрузчик
            # обновлений не всегда имеет доступ к HttpOnly-cookie WebView.
            if path in ("/api/app/version", "/api/app/apk"):
                self.handle_app_update(path)
                return
            conn = db.connect()
            try:
                if path == "/api/auth/status":
                    self.auth_status(conn)
                    return
                user = self.session_user(conn)
                if (user is None
                        and path.startswith(("/api/audio/", "/api/cover/"))):
                    # Нативному загрузчику Android не всегда доступна
                    # HttpOnly-cookie WebView, поэтому файлы можно открыть
                    # по отдельному токену скачивания.
                    user = self.download_user(conn)
                if user is None:
                    self.require_auth()
                    return
                self.handle_api_get(path, query, conn, user)
            except BrokenPipeError:
                pass
            except Exception as exc:  # noqa: BLE001
                self.send_error_json(500, str(exc))
            finally:
                conn.close()
            return

        if path == "/":
            path = "/index.html"
        elif path in ("/requests", "/requests/", "/requests.html"):
            # Страница запросов на скачивание с подтверждением.
            path = "/requests.html"
        elif path in ("/login", "/register", "/join"):
            # Прямая ссылка на экран входа: отдаём то же приложение,
            # а клиент сразу открывает форму в нужном режиме.
            path = "/index.html"
        web_root = config.WEB_DIR.resolve()
        target = (web_root / path.lstrip("/")).resolve()
        if not target.is_relative_to(web_root) or not target.is_file():
            self.send_error_json(404, "not found")
            return
        self.serve_file(target)

    def do_HEAD(self) -> None:  # noqa: N802
        self.do_GET()

    def do_DELETE(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        conn = db.connect()
        try:
            user = self.session_user(conn)
            if user is None:
                self.require_auth()
                return
            if not self.same_origin():
                self.send_error_json(403, "Запрос с чужого сайта отклонён.")
                return
            m = re.fullmatch(r"/api/videos/([0-9]+)", path)
            if not m:
                self.send_error_json(404, "not found")
                return
            self.delete_video(conn, user, int(m.group(1)))
        except Exception as exc:  # noqa: BLE001
            self.send_error_json(500, str(exc))
        finally:
            conn.close()

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        is_upload = path == "/api/library-request/upload"
        body = {} if is_upload else self.read_json()
        conn = db.connect()
        try:
            if path == "/api/auth/register":
                self.auth_register(conn, body)
                return
            if path == "/api/auth/login":
                self.auth_login(conn, body)
                return
            if path == "/api/auth/logout":
                self.auth_logout(conn)
                return

            if not path.startswith("/api/"):
                self.send_error_json(404, "not found")
                return
            user = self.session_user(conn)
            if user is None and is_upload:
                # Android-нативная загрузка из офлайн-хранилища может не иметь
                # HttpOnly-cookie; разрешаем тот же download-token, что и для
                # /api/audio. same_origin для нативного клиента (без Origin) ок.
                user = self.download_user(conn)
            if user is None:
                self.require_auth()
                return
            if not self.same_origin():
                self.send_error_json(403, "Запрос с чужого сайта отклонён.")
                return
            user_id = int(user["id"])

            if path == "/api/auth/download-token":
                token = accounts.create_download_token(conn, user_id)
                conn.commit()
                self.send_json({
                    "token": token,
                    "expires_in": accounts.DOWNLOAD_TOKEN_TTL,
                })
            elif path == "/api/client/diag":
                self.log_client_diag(body, user_id)
            elif path == "/api/youtube/download":
                self.youtube_download(conn, user, body)
            elif path == "/api/youtube/device":
                self.youtube_device_download(user, body)
            elif path == "/api/youtube/video/download":
                self.youtube_video_download(user, body)
            elif path == "/api/youtube/video/device":
                self.youtube_video_device_download(user, body)
            elif (m := re.fullmatch(r"/api/video/([0-9]+)/play", path)):
                video_id = int(m.group(1))
                if db.get_video(conn, video_id) is None:
                    self.send_error_json(404, "video not found")
                    return
                db.record_video_play(conn, video_id)
                conn.commit()
                self.send_json({"ok": True})
            elif path == "/api/like":
                track_id = int(body.get("id", 0))
                if not db.get_track(conn, track_id):
                    self.send_error_json(404, "track not found")
                    return
                liked = bool(body.get("liked"))
                db.set_liked(conn, user_id, track_id, liked)
                conn.commit()
                self.send_json({
                    "ok": True, "id": track_id, "liked": liked,
                    "disliked": False if liked else None,
                })
            elif path == "/api/dislike":
                track_id = int(body.get("id", 0))
                if not db.get_track(conn, track_id):
                    self.send_error_json(404, "track not found")
                    return
                disliked = bool(body.get("disliked"))
                db.set_disliked(conn, user_id, track_id, disliked)
                conn.commit()
                self.send_json({
                    "ok": True, "id": track_id, "disliked": disliked,
                    "liked": False if disliked else None,
                })
            elif path == "/api/play":
                track_id = int(body.get("id", 0))
                if not db.get_track(conn, track_id):
                    self.send_error_json(404, "track not found")
                    return
                seconds = float(body.get("seconds", 0) or 0)
                completed = bool(body.get("completed"))
                if bool(body.get("finish")):
                    db.finish_play(conn, user_id, track_id, seconds, completed)
                else:
                    db.record_play(conn, user_id, track_id, seconds, completed)
                conn.commit()
                self.send_json({"ok": True})
            elif path == "/api/skip":
                track_id = int(body.get("id", 0))
                if not db.get_track(conn, track_id):
                    self.send_error_json(404, "track not found")
                    return
                db.record_skip(conn, user_id, track_id)
                conn.commit()
                self.send_json({"ok": True})
            elif is_upload:
                self.library_request_upload(conn, user, parsed)
            elif path == "/api/share":
                self.share_create(conn, user, body)
            elif (m := re.fullmatch(r"/api/share/(\d+)/(accept|decline|cancel)", path)):
                self.share_resolve(conn, user, int(m.group(1)), m.group(2))
            elif (m := re.fullmatch(r"/api/share/(\d+)/download-token", path)):
                self.share_download_token(conn, user, int(m.group(1)))
            elif (m := re.fullmatch(r"/api/library-request/(\d+)/(approve|reject)", path)):
                self.library_request_resolve(conn, user, int(m.group(1)), m.group(2))
            elif (m := re.fullmatch(r"/api/admin/users/(\d+)/password", path)):
                self.admin_reset_password(conn, user, int(m.group(1)), body)
            elif path == "/api/scan":
                force = bool(body.get("force"))
                started = start_scan(force=force)
                self.send_json({"started": started, "scan": dict(SCAN_STATE)})
            else:
                self.send_error_json(404, "not found")
        except (ValueError, TypeError) as exc:
            self.send_error_json(400, str(exc))
        finally:
            conn.close()

    # --- загрузка с YouTube (yt-dlp) ------------------------------------

    def youtube_download(self, conn, user, body: dict) -> None:
        if not user["is_admin"]:
            self.send_error_json(403, "Скачивать с YouTube может только администратор")
            return
        if not bool(body.get("confirm")):
            self.send_error_json(
                400,
                "Подтвердите, что вы отвечаете за соблюдение авторских прав "
                "и правил YouTube",
            )
            return
        try:
            url = youtubedl.validate_url(str(body.get("url", "")))
        except youtubedl.YoutubeError as exc:
            self.send_error_json(400, str(exc))
            return
        if not youtubedl.available():
            self.send_error_json(
                503,
                "yt-dlp не установлен на сервере. Установите его: "
                "python3 -m pip install --user yt-dlp",
            )
            return

        with YOUTUBE_LOCK:
            if YOUTUBE_JOB.get("status") in (
                    "queued", "downloading", "converting", "importing", "scanning"):
                self.send_error_json(
                    409, "Другое видео уже скачивается — дождитесь завершения")
                return
            job = {
                "id": f"{int(time.time() * 1000)}",
                "status": "queued",
                "progress": 0,
                "detail": "В очереди…",
                "error": "",
                "title": "",
                "url": url,
                "created_at": time.time(),
                "finished_at": None,
            }
            YOUTUBE_JOB.clear()
            YOUTUBE_JOB.update(job)
            # Работаем с тем же словарём, который читает /api/youtube/status.
            shared_job = YOUTUBE_JOB

        threading.Thread(
            target=_youtube_work, args=(shared_job, url),
            name="mymusic-youtube", daemon=True,
        ).start()
        self.send_json({"ok": True, "job": youtube_job_public(shared_job)},
                       status=202)

    def youtube_video_download(self, user, body: dict) -> None:
        """Скачать одно видео с YouTube в библиотеку сервера (только админ)."""
        if not user["is_admin"]:
            self.send_error_json(403, "Скачивать видео может только администратор")
            return
        if not bool(body.get("confirm")):
            self.send_error_json(
                400,
                "Подтвердите, что вы отвечаете за соблюдение авторских прав "
                "и правил YouTube",
            )
            return
        try:
            url = youtubedl.validate_target(str(body.get("url", "")))[0]
        except youtubedl.YoutubeError as exc:
            self.send_error_json(400, str(exc))
            return
        if not youtubedl.available():
            self.send_error_json(
                503,
                "yt-dlp не установлен на сервере. Установите его: "
                "python3 -m pip install --user yt-dlp",
            )
            return
        with YOUTUBE_LOCK:
            if YOUTUBE_VIDEO_JOB.get("status") in YOUTUBE_ACTIVE:
                self.send_error_json(409, "Видео уже скачивается — дождитесь завершения")
                return
            job = {
                "id": f"{int(time.time() * 1000)}",
                "status": "queued", "progress": 0, "detail": "В очереди…",
                "error": "", "title": "", "url": url,
                "created_at": time.time(), "finished_at": None,
            }
            YOUTUBE_VIDEO_JOB.clear()
            YOUTUBE_VIDEO_JOB.update(job)
            shared_job = YOUTUBE_VIDEO_JOB
        threading.Thread(
            target=_video_work, args=(shared_job, url),
            name="mymusic-youtube-video", daemon=True,
        ).start()
        self.send_json({"ok": True, "job": youtube_job_public(shared_job)},
                       status=202)

    def youtube_video_status(self) -> None:
        with YOUTUBE_LOCK:
            job = dict(YOUTUBE_VIDEO_JOB)
        self.send_json({
            "job": youtube_job_public(job) if job else None,
            "available": youtubedl.available(),
        })

    def youtube_video_device_download(self, user, body: dict) -> None:
        """Видео «на устройство»: доступно всем, в библиотеку сервера не идёт."""
        if not bool(body.get("confirm")):
            self.send_error_json(
                400,
                "Подтвердите, что вы отвечаете за соблюдение авторских прав "
                "и правил YouTube",
            )
            return
        try:
            url = youtubedl.validate_target(str(body.get("url", "")))[0]
        except youtubedl.YoutubeError as exc:
            self.send_error_json(400, str(exc))
            return
        if not youtubedl.available():
            self.send_error_json(503, "yt-dlp не установлен на сервере")
            return
        _youtube_device_cleanup()
        user_id = int(user["id"])
        with YOUTUBE_LOCK:
            current = YOUTUBE_VIDEO_DEVICE_JOBS.get(user_id)
            if current and current.get("status") in YOUTUBE_ACTIVE:
                self.send_error_json(409, "Видео уже скачивается — дождитесь завершения")
                return
            old = YOUTUBE_VIDEO_DEVICE_JOBS.pop(user_id, None)
            job = {
                "id": f"{int(time.time() * 1000)}",
                "user_id": user_id,
                "status": "queued", "progress": 0, "detail": "В очереди…",
                "error": "", "title": "", "url": url,
                "filename": "", "size": 0,
                "created_at": time.time(), "finished_at": None,
            }
            YOUTUBE_VIDEO_DEVICE_JOBS[user_id] = job
        if old:
            shutil.rmtree(config.DATA_DIR / "ytdl-video-device" / str(old.get("id")),
                          ignore_errors=True)
        threading.Thread(
            target=_youtube_video_device_work, args=(job, url),
            name="mymusic-youtube-video-device", daemon=True,
        ).start()
        self.send_json({"ok": True, "job": youtube_device_job_public(job, video=True)},
                       status=202)

    def youtube_video_device_status(self, user) -> None:
        _youtube_device_cleanup()
        with YOUTUBE_LOCK:
            job = YOUTUBE_VIDEO_DEVICE_JOBS.get(int(user["id"]))
            snapshot = dict(job) if job else None
        self.send_json({
            "job": youtube_device_job_public(snapshot, video=True) if snapshot else None,
            "available": youtubedl.available(),
        })

    def youtube_video_device_file(self, user, job_id: str) -> None:
        user_id = int(user["id"])
        with YOUTUBE_LOCK:
            job = YOUTUBE_VIDEO_DEVICE_JOBS.get(user_id)
            if not job or str(job.get("id")) != job_id or job.get("status") != "ready":
                self.send_error_json(404, "Загрузка не найдена или ещё не готова")
                return
            filename = youtubedl._safe_name(str(job.get("filename", "")))
            base = (config.DATA_DIR / "ytdl-video-device" / job_id).resolve()
            target = (base / filename).resolve()
            if not target.is_relative_to(base) or not target.is_file():
                self.send_error_json(404, "Файл не найден")
                return
            snapshot = dict(job)
        mime = mimetypes.guess_type(filename)[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(target.stat().st_size))
        self.send_header("Content-Disposition",
                         f"attachment; filename*=UTF-8''{quote(filename)}")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            with open(target, "rb") as fh:
                shutil.copyfileobj(fh, self.wfile, 256 * 1024)
        _youtube_update(job, status="done", detail="Файл сохранён на устройство",
                        finished_at=time.time())
        shutil.rmtree(base, ignore_errors=True)

    def list_videos(self, conn, query: dict) -> None:
        q = (query.get("q", [""])[0] or "").strip()
        rows = db.list_videos(conn, q=q)
        self.send_json({"videos": [db.video_public(r) for r in rows]})

    def get_video(self, conn, video_id: int) -> None:
        row = db.get_video(conn, video_id)
        if row is None:
            self.send_error_json(404, "video not found")
            return
        self.send_json({"video": db.video_public(row)})

    def delete_video(self, conn, user, video_id: int) -> None:
        if not user["is_admin"]:
            self.send_error_json(403, "Удалять видео может только администратор")
            return
        row = db.get_video(conn, video_id)
        if row is None:
            self.send_error_json(404, "video not found")
            return
        path = Path(row["path"])
        base = config.VIDEO_DIR.resolve()
        if path.resolve().is_relative_to(base):
            try:
                path.unlink()
            except OSError:
                pass
        db.delete_video(conn, video_id)
        conn.commit()
        self.send_json({"ok": True})

    def youtube_device_download(self, user, body: dict) -> None:
        """Скачивание на устройство пользователя: доступно всем профилям.

        Файл готовится на сервере во временной папке, а затем отдаётся клиенту
        как обычная загрузка. В общую фонотеку он не попадает — для этого есть
        отдельный админский режим.
        """
        if not bool(body.get("confirm")):
            self.send_error_json(
                400,
                "Подтвердите, что вы отвечаете за соблюдение авторских прав "
                "и правил YouTube",
            )
            return
        try:
            url = youtubedl.validate_url(str(body.get("url", "")))
        except youtubedl.YoutubeError as exc:
            self.send_error_json(400, str(exc))
            return
        if not youtubedl.available():
            self.send_error_json(
                503,
                "yt-dlp не установлен на сервере. Установите его: "
                "python3 -m pip install --user yt-dlp",
            )
            return

        _youtube_device_cleanup()
        user_id = int(user["id"])
        with YOUTUBE_LOCK:
            current = YOUTUBE_DEVICE_JOBS.get(user_id)
            if current and current.get("status") in YOUTUBE_ACTIVE:
                self.send_error_json(
                    409, "Видео уже скачивается — дождитесь завершения")
                return
            # Прошлая готовая загрузка больше не нужна: заменяем её новой.
            old = YOUTUBE_DEVICE_JOBS.pop(user_id, None)
            job = {
                "id": f"{int(time.time() * 1000)}",
                "user_id": user_id,
                "status": "queued",
                "progress": 0,
                "detail": "В очереди…",
                "error": "",
                "title": "",
                "url": url,
                "filename": "",
                "size": 0,
                "created_at": time.time(),
                "finished_at": None,
            }
            YOUTUBE_DEVICE_JOBS[user_id] = job
        if old:
            shutil.rmtree(
                config.DATA_DIR / "ytdl-device" / str(old.get("id")),
                ignore_errors=True,
            )

        threading.Thread(
            target=_youtube_device_work, args=(job, url),
            name="mymusic-youtube-device", daemon=True,
        ).start()
        self.send_json(
            {"ok": True, "job": youtube_device_job_public(job)}, status=202)

    def youtube_device_status(self, user) -> None:
        _youtube_device_cleanup()
        with YOUTUBE_LOCK:
            job = YOUTUBE_DEVICE_JOBS.get(int(user["id"]))
            snapshot = dict(job) if job else None
        self.send_json({
            "job": youtube_device_job_public(snapshot) if snapshot else None,
            "available": youtubedl.available(),
        })

    def youtube_device_file(self, user, job_id: str) -> None:
        user_id = int(user["id"])
        with YOUTUBE_LOCK:
            job = YOUTUBE_DEVICE_JOBS.get(user_id)
            if not job or str(job.get("id")) != job_id:
                self.send_error_json(404, "Загрузка не найдена")
                return
            if job.get("status") != "ready":
                self.send_error_json(404, "Файл ещё не готов")
                return
            snapshot = dict(job)
        filename = youtubedl._safe_name(str(snapshot.get("filename", "")))
        target = (config.DATA_DIR / "ytdl-device" / job_id / filename).resolve()
        base = (config.DATA_DIR / "ytdl-device" / job_id).resolve()
        if not target.is_relative_to(base) or not target.is_file():
            self.send_error_json(404, "Файл не найден")
            return
        try:
            handle = open(target, "rb")
        except OSError:
            self.send_error_json(404, "Файл не найден")
            return
        try:
            size = target.stat().st_size
            mime = mimetypes.guess_type(filename)[0] or "application/octet-stream"
            quoted = quote(filename)
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(size))
            self.send_header(
                "Content-Disposition",
                f"attachment; filename=\"youtube-audio{Path(filename).suffix}\"; "
                f"filename*=UTF-8''{quoted}",
            )
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if self.command != "HEAD":
                with handle:
                    shutil.copyfileobj(handle, self.wfile, 256 * 1024)
            else:
                handle.close()
        except (BrokenPipeError, ConnectionResetError):
            # Клиент оборвал загрузку — оставляем файл, чтобы можно было
            # повторить, и не отмечаем задание завершённым.
            try:
                handle.close()
            except Exception:
                pass
            return
        except OSError:
            self.send_error_json(404, "Файл не найден")
            return
        # Файл уже у клиента — на сервере он не нужен.
        _youtube_update(job, status="done", detail="Файл сохранён на устройство",
                        finished_at=time.time())
        shutil.rmtree(config.DATA_DIR / "ytdl-device" / job_id, ignore_errors=True)

    # --- запросы на скачивание между пользователями --------------------

    def share_payload(self, conn, row: dict) -> dict:
        track = db.get_track(conn, int(row["track_id"]))
        data = dict(row)
        data["track"] = serialize(track) if track is not None else None
        return data

    def share_create(self, conn, user, body: dict) -> None:
        user_id = int(user["id"])
        try:
            track_id = int(body.get("track_id", body.get("id", 0)))
        except (TypeError, ValueError):
            self.send_error_json(400, "Нужен track_id")
            return
        if track_id <= 0 or not db.get_track(conn, track_id):
            self.send_error_json(404, "track not found")
            return

        to_user_id = body.get("to_user_id", body.get("to"))
        recipient = None
        if isinstance(to_user_id, int) or (isinstance(to_user_id, str) and to_user_id.isdigit()):
            recipient = conn.execute(
                "SELECT * FROM users WHERE id = ?", (int(to_user_id),)
            ).fetchone()
        elif isinstance(to_user_id, str) and to_user_id.strip():
            recipient = accounts.find_user(conn, to_user_id.strip())
        if recipient is None:
            self.send_error_json(404, "Пользователь-получатель не найден")
            return
        if int(recipient["id"]) == user_id:
            self.send_error_json(400, "Нельзя отправить запрос самому себе")
            return

        note = str(body.get("note", "") or "")[:500]
        pending = db.find_pending_share(conn, track_id, user_id, int(recipient["id"]))
        if pending is not None:
            conn.commit()
            self.send_json({"ok": True, "request": self.share_payload(conn, dict(pending)),
                            "duplicate": True})
            return

        request_id = db.create_share_request(conn, track_id, user_id, int(recipient["id"]), note)
        conn.commit()
        row = db.get_share_request(conn, request_id)
        self.send_json({"ok": True, "request": self.share_payload(conn, dict(row))}, status=201)

    def share_resolve(self, conn, user, request_id: int, action: str) -> None:
        row = db.get_share_request(conn, request_id)
        if row is None:
            self.send_error_json(404, "request not found")
            return
        if row["status"] != "pending":
            self.send_error_json(409, "Запрос уже обработан")
            return
        user_id = int(user["id"])
        data = dict(row)

        if action in ("accept", "decline"):
            if int(row["to_user"]) != user_id:
                self.send_error_json(403, "Подтвердить может только получатель")
                return
            db.set_share_status(conn, request_id, "accepted" if action == "accept" else "declined")
        elif action == "cancel":
            if int(row["from_user"]) != user_id:
                self.send_error_json(403, "Отменить может только отправитель")
                return
            db.set_share_status(conn, request_id, "cancelled")
        else:
            self.send_error_json(400, "unknown action")
            return

        conn.commit()
        updated = db.get_share_request(conn, request_id)
        payload = self.share_payload(conn, dict(updated))
        # После accept отдаём данные для скачивания (download-token берётся отдельно).
        payload["downloadable"] = updated["status"] == "accepted"
        self.send_json({"ok": True, "request": payload})

    def share_download_token(self, conn, user, request_id: int) -> None:
        row = db.get_share_request(conn, request_id)
        if row is None:
            self.send_error_json(404, "request not found")
            return
        if row["status"] != "accepted":
            self.send_error_json(403, "Трек ещё не подтверждён получателем")
            return
        user_id = int(user["id"])
        if user_id not in (int(row["from_user"]), int(row["to_user"])):
            self.send_error_json(403, "Нет доступа к этому запросу")
            return
        token = accounts.create_download_token(conn, user_id)
        conn.commit()
        self.send_json({"token": token, "expires_in": accounts.DOWNLOAD_TOKEN_TTL,
                        "audio_url": f"/api/audio/{int(row['track_id'])}",
                        "track_id": int(row["track_id"])})

    # --- запросы добавить музыку на главный сервер ---------------------

    def library_request_upload(self, conn, user, parsed) -> None:
        user_id = int(user["id"])
        try:
            raw = self.read_raw_body(MAX_UPLOAD)
        except ValueError as exc:
            self.send_error_json(413, str(exc))
            return

        fields, files = parse_multipart(raw, self.headers.get("Content-Type", ""))
        upload = files.get("file") or files.get("audio")
        if upload is None and raw and not files:
            # raw-тело без multipart: имя/теги в query
            filename = (parse_qs(parsed.query).get("name", ["track"])[0])
            upload = (filename, self.headers.get("Content-Type", ""), raw)
            for key in ("title", "artist", "album", "note"):
                fields.setdefault(key, parse_qs(parsed.query).get(key, [""])[0])

        if upload is None:
            self.send_error_json(400, "Нужен файл (multipart field 'file' или raw body)")
            return

        original_name, _mime, content = upload
        if not content:
            self.send_error_json(400, "Пустой файл")
            return

        safe_name = safe_filename(original_name or "track")
        ext = Path(safe_name).suffix.lower()
        if ext not in config.AUDIO_EXTENSIONS:
            self.send_error_json(400, "Формат не поддерживается: " + (ext or "без расширения"))
            return

        upload_root = config.DATA_DIR / UPLOAD_DIR_NAME
        upload_root.mkdir(parents=True, exist_ok=True)
        request_root = Path(tempfile.mkdtemp(prefix="req-", dir=str(upload_root)))
        stored = request_root / safe_name
        stored.write_bytes(content)

        title = (fields.get("title") or Path(safe_name).stem).strip()
        artist = (fields.get("artist") or "").strip()
        album = (fields.get("album") or "").strip()
        note = (fields.get("note") or "").strip()[:500]

        request_id = db.create_library_request(
            conn, user_id, title=title, artist=artist, album=album, note=note,
            original_name=safe_name, stored_path=str(stored), size=len(content),
        )
        conn.commit()
        row = db.get_library_request(conn, request_id)
        self.send_json({"ok": True, "request": self.library_request_payload(row)}, status=201)

    def library_request_payload(self, row) -> dict:
        data = dict(row)
        data.pop("stored_path", None)   # внутренний путь наружу не отдаём
        return data

    def library_request_resolve(self, conn, user, request_id: int, action: str) -> None:
        if not self.require_admin(user):
            return
        row = db.get_library_request(conn, request_id)
        if row is None:
            self.send_error_json(404, "request not found")
            return
        if row["status"] != "pending":
            self.send_error_json(409, "Запрос уже обработан")
            return
        admin_id = int(user["id"])
        stored_path = row["stored_path"]

        if action == "reject":
            if stored_path:
                self._remove_request_file(stored_path)
            db.update_library_request(conn, request_id, status="rejected",
                                      resolved_at=time.time(), admin_id=admin_id,
                                      stored_path="")
            conn.commit()
            self.send_json({"ok": True, "request": self.library_request_payload(
                db.get_library_request(conn, request_id))})
            return

        # approve
        try:
            target_track_id = self._approve_library_request(conn, row, admin_id)
        except Exception as exc:  # noqa: BLE001
            db.update_library_request(conn, request_id, status="failed",
                                      resolved_at=time.time(), admin_id=admin_id,
                                      error=str(exc))
            conn.commit()
            self.send_error_json(500, "Не удалось добавить на сервер: " + str(exc))
            return

        conn.commit()
        self.send_json({"ok": True, "request": self.library_request_payload(
            db.get_library_request(conn, request_id)), "track_id": target_track_id,
            "scan_started": True})

    def _approve_library_request(self, conn, row, admin_id: int) -> int | None:
        request_id = int(row["id"])
        stored_path = row["stored_path"]
        if not stored_path or not Path(stored_path).is_file():
            raise ValueError("Загруженный файл не найден")

        upload_root = (config.DATA_DIR / UPLOAD_DIR_NAME).resolve()
        source = Path(stored_path).resolve()
        if not source.is_relative_to(upload_root):
            raise ValueError("Недопустимый путь к загруженному файлу")

        library_dir = config.LIBRARY_DIR.resolve()
        library_dir.mkdir(parents=True, exist_ok=True)

        # Имя файла для фонотеки; теги внутри файла не переписываем.
        filename = safe_filename(row["original_name"] or (row["title"] + source.suffix))
        if not Path(filename).suffix:
            filename = filename + source.suffix
        target = unique_path(library_dir, filename)

        shutil.copy2(str(source), str(target))
        self._remove_request_file(stored_path)

        db.update_library_request(conn, request_id, status="added",
                                  resolved_at=time.time(), admin_id=admin_id,
                                  stored_path="", error="")
        # Фиксируем перед сканированием, чтобы оно увидело файл.
        conn.commit()
        start_scan(force=False)

        track_id = None
        try:
            row_found = conn.execute(
                "SELECT id FROM tracks WHERE path = ?", (str(target.resolve()),)
            ).fetchone()
            if row_found is not None:
                track_id = int(row_found["id"])
        except sqlite3.Error:
            track_id = None
        if track_id is not None:
            db.update_library_request(conn, request_id, target_track_id=track_id)
        return track_id

    def _remove_request_file(self, stored_path: str) -> None:
        try:
            source = Path(stored_path).resolve()
            upload_root = (config.DATA_DIR / UPLOAD_DIR_NAME).resolve()
            if source.is_relative_to(upload_root) and source.is_file():
                source.unlink()
            parent = source.parent
            if parent != upload_root and parent.is_dir() and not any(parent.iterdir()):
                parent.rmdir()
        except (OSError, ValueError):
            pass

    def admin_reset_password(self, conn, user, target_id: int, body: dict) -> None:
        """Админ задаёт новый пароль пользователю.

        Старый пароль посмотреть нельзя: в базе лежит только необратимый хеш.
        Если пользователь забыл пароль, администратор генерирует новый
        (например, ``kofe-4821``) и передаёт его лично.
        """
        if not self.require_admin(user):
            return
        target = accounts.get_user(conn, target_id)
        if target is None:
            self.send_error_json(404, "Пользователь не найден")
            return
        password = str(body.get("password") or "").strip()
        if not password:
            password = accounts.generate_password()
        try:
            password = accounts.set_password(conn, target_id, password)
        except accounts.AuthError as exc:
            self.send_error_json(exc.status, str(exc))
            return
        conn.commit()
        self.send_json({
            "ok": True,
            "id": int(target["id"]),
            "username": target["username"],
            "display_name": target["display_name"] or target["username"],
            "password": password,
        })

    def log_client_diag(self, body: dict, user_id: int) -> None:
        """Журнал ошибок клиента (например, почему не скачался трек)."""
        entry = {
            "ts": time.time(),
            "user_id": int(user_id),
            "ip": self.client_address[0],
            "ua": self.headers.get("User-Agent", ""),
            "data": body,
        }
        try:
            config.DATA_DIR.mkdir(parents=True, exist_ok=True)
            target = config.DATA_DIR / "client.log"
            if target.exists() and target.stat().st_size > 1_000_000:
                target.replace(target.with_name("client.log.1"))
            with open(target, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except OSError:
            pass
        self.send_json({"ok": True})

    def handle_api_get(self, path: str, query: dict, conn, user) -> None:
        api = Api(conn, user)

        if path == "/api/users":
            user_id = int(user["id"])
            users = [u for u in db.list_users(conn) if int(u["id"]) != user_id]
            # Для выбора получателя достаточно имени; время входа не нужно.
            self.send_json({"users": [
                {
                    "id": u["id"],
                    "username": u["username"],
                    "display_name": u["display_name"],
                    "is_admin": bool(u["is_admin"]),
                }
                for u in users
            ]})
        elif path == "/api/admin/users":
            if not self.require_admin(user):
                return
            users = []
            for item in db.list_users(conn):
                entry = dict(item)
                entry["priority"] = recommend.user_priority_summary(
                    db.user_priority_rows(conn, int(item["id"]))
                )
                users.append(entry)
            self.send_json({"users": users})
        elif (m := re.fullmatch(r"/api/admin/users/(\d+)/priority", path)):
            if not self.require_admin(user):
                return
            target = accounts.get_user(conn, int(m.group(1)))
            if target is None:
                self.send_error_json(404, "Пользователь не найден")
                return
            rows = db.user_priority_rows(conn, int(target["id"]))
            self.send_json({
                "user": {
                    "id": int(target["id"]),
                    "username": target["username"],
                    "display_name": target["display_name"] or target["username"],
                    "is_admin": bool(target["is_admin"]),
                },
                "summary": recommend.user_priority_summary(rows),
                "tracks": recommend.user_priority_tracks(rows),
            })
        elif path == "/api/share/incoming":
            rows = db.list_share_requests(conn, int(user["id"]), "incoming")
            self.send_json({"requests": [self.share_payload(conn, r) for r in rows]})
        elif path == "/api/share/count":
            # Лёгкий счётчик для бейджа: без сериализации треков.
            user_id = int(user["id"])
            pending = conn.execute(
                "SELECT COUNT(*) AS n FROM share_requests "
                "WHERE to_user = ? AND status = 'pending'", (user_id,)
            ).fetchone()
            library_pending = 0
            if user["is_admin"]:
                library_pending = conn.execute(
                    "SELECT COUNT(*) AS n FROM library_requests WHERE status = 'pending'"
                ).fetchone()
            self.send_json({
                "pending": int(pending["n"]) if pending else 0,
                "library_pending": int(library_pending["n"]) if library_pending else 0,
            })
        elif path == "/api/youtube/status":
            if not user["is_admin"]:
                self.send_error_json(403, "Доступно только администратору")
                return
            with YOUTUBE_LOCK:
                job = dict(YOUTUBE_JOB)
            self.send_json({
                "job": youtube_job_public(job) if job else None,
                "available": youtubedl.available(),
            })
        elif path == "/api/youtube/video/status":
            self.youtube_video_status()
        elif path == "/api/youtube/video/device/status":
            self.youtube_video_device_status(user)
        elif (m := re.fullmatch(r"/api/youtube/video/device/([0-9]+)/file", path)):
            self.youtube_video_device_file(user, m.group(1))
        elif path == "/api/youtube/device/status":
            self.youtube_device_status(user)
        elif (m := re.fullmatch(r"/api/youtube/device/([0-9]+)/file", path)):
            self.youtube_device_file(user, m.group(1))
        elif path == "/api/videos":
            self.list_videos(conn, query)
        elif (m := re.fullmatch(r"/api/videos/([0-9]+)", path)):
            self.get_video(conn, int(m.group(1)))
        elif (m := re.fullmatch(r"/api/video/([0-9]+)", path)):
            row = db.get_video(conn, int(m.group(1)))
            if row is None:
                self.send_error_json(404, "video not found")
                return
            self.serve_media_file(row["path"], cache_control="private, max-age=86400")
        elif path == "/api/share/outgoing":
            rows = db.list_share_requests(conn, int(user["id"]), "outgoing")
            self.send_json({"requests": [self.share_payload(conn, r) for r in rows]})
        elif path == "/api/library-requests":
            admin_all = bool(query.get("all", ["0"])[0] in ("1", "true", "yes")) and bool(user["is_admin"])
            rows = db.list_library_requests(conn, int(user["id"]), admin_all=admin_all)
            self.send_json({"requests": [self.library_request_payload(r) for r in rows]})
        elif path == "/api/bootstrap":
            self.send_json(api.bootstrap())
        elif path == "/api/tracks/new":
            # Треки, добавленные в фонотеку после указанного времени.
            # Android-клиент использует это для автозагрузки новинок.
            try:
                since = float(query.get("since", ["0"])[0] or 0)
            except ValueError:
                since = 0.0
            try:
                limit = min(200, max(1, int(query.get("limit", ["100"])[0])))
            except ValueError:
                limit = 100
            fresh = sorted(
                (r for r in api.rows if (r["added_at"] or 0) > since),
                key=lambda r: (r["added_at"] or 0, int(r["id"])),
            )
            latest = max((r["added_at"] or 0 for r in api.rows), default=0)
            self.send_json({
                "tracks": [serialize(r) for r in fresh[:limit]],
                "count": len(fresh),
                "latest": latest,
            })
        elif path == "/api/tracks":
            q = (query.get("q", [""])[0] or "").strip().lower()
            artist = query.get("artist", [""])[0]
            album = query.get("album", [""])[0]
            liked = query.get("liked", [""])[0] == "1"
            rows = api.rows
            if artist:
                rows = [r for r in rows if (r["artist"] or "").lower() == artist.lower()]
            if album:
                rows = [r for r in rows if (r["album"] or "").lower() == album.lower()]
            if liked:
                rows = [r for r in rows if r["liked"]]
            if q:
                rows = [r for r in rows if q in " ".join(
                    (r["title"] or "", r["artist"] or "", r["album"] or "", r["genre"] or "")
                ).lower()]
            # Для поиска в запросах/подборщике не нужно отдавать всю фонотеку.
            total = len(rows)
            try:
                limit = int(query.get("limit", ["0"])[0] or 0)
            except (TypeError, ValueError):
                limit = 0
            if limit > 0:
                rows = rows[:limit]
            self.send_json({"tracks": [serialize(r) for r in rows], "count": total})
        elif path.startswith("/api/tracks/"):
            track_id = int(path.rsplit("/", 1)[1])
            row = api.by_id.get(track_id)
            if not row:
                self.send_error_json(404, "track not found")
                return
            rec = recommend.Recommender(api.rows)
            similar = rec.similar(track_id, k=12)
            self.send_json({
                "track": serialize(row),
                "similar": [serialize(api.by_id[i]) for i in similar if i in api.by_id],
            })
        elif path == "/api/wave":
            seed = query.get("seed", [""])[0]
            exclude_raw = query.get("exclude", [""])[0]
            exclude = {int(x) for x in re.findall(r"\d+", exclude_raw)}
            try:
                limit = min(50, max(1, int(query.get("limit", ["20"])[0])))
            except ValueError:
                limit = 20
            self.send_json(api.wave(
                seed, exclude, limit,
                exclude_artists=_query_list(query, "not_artists"),
                exclude_genres=_query_list(query, "not_genres"),
            ))
        elif path == "/api/wave/filters":
            self.send_json(api.wave_filters())
        elif path == "/api/collection" or path.startswith("/api/collection/"):
            key = query.get("key", [""])[0]
            if path.startswith("/api/collection/"):
                key = path.split("/api/collection/", 1)[1]
            seed = None
            seed_raw = query.get("seed", [""])[0]
            if seed_raw:
                try:
                    seed = int(seed_raw)
                except ValueError:
                    seed = None
            collection = recommend.build_collection(api.rows, key, seed=seed)
            if not collection:
                self.send_error_json(404, "collection not found")
                return
            payload = api.collection_payload(collection)
            self.send_json({
                "collection": payload,
                "tracks": api.tracks(payload["track_ids"]),
            })
        elif path == "/api/scan":
            self.send_json({"scan": dict(SCAN_STATE)})
        elif path.startswith("/api/cover/"):
            cover = path[len("/api/cover/"):]
            self.serve_cover(cover)
        elif path.startswith("/api/audio/"):
            try:
                track_id = int(path.rsplit("/", 1)[1])
            except ValueError:
                self.send_error_json(400, "bad id")
                return
            row = api.by_id.get(track_id)
            if not row:
                self.send_error_json(404, "track not found")
                return
            self.serve_audio(row["path"])
        else:
            self.send_error_json(404, "not found")

    # --- обновление Android-приложения ---------------------------------
    def handle_app_update(self, path: str) -> None:
        """Отдаёт метаданные и APK, собранные build-apk.sh.

        ``android/update.json`` пишется рядом с APK при сборке. Телефон
        сравнивает versionCode со своей версией и предлагает установку.
        """
        meta_path = config.UPDATE_DIR / "update.json"
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.send_error_json(
                503,
                "Обновление ещё не собрано. Запустите android/build-apk.sh "
                "на компьютере с сервером.",
            )
            return
        if not isinstance(meta, dict):
            self.send_error_json(503, "Некорректный update.json")
            return
        file_name = os.path.basename(str(meta.get("file") or ""))
        base = config.UPDATE_DIR.resolve()
        target = (base / file_name).resolve()
        if not file_name or not target.is_relative_to(base) or not target.is_file():
            self.send_error_json(404, "Файл обновления не найден")
            return

        if path == "/api/app/version":
            try:
                version_code = int(meta.get("versionCode") or 0)
            except (TypeError, ValueError):
                version_code = 0
            self.send_json({
                "versionCode": version_code,
                "versionName": str(meta.get("versionName") or ""),
                "file": file_name,
                "size": target.stat().st_size,
                "sha256": str(meta.get("sha256") or ""),
                "builtAt": meta.get("builtAt"),
                "notes": str(meta.get("notes") or ""),
                "download_url": "/api/app/apk",
            })
            return

        self.serve_file(target)

    # --- файлы ---------------------------------------------------------
    def serve_file(self, target: Path) -> None:
        try:
            data = target.read_bytes()
        except OSError:
            self.send_error_json(404, "not found")
            return
        mime = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass

    def serve_cover(self, relative: str) -> None:
        base = config.COVER_DIR.resolve()
        target = (base / relative).resolve()
        if not target.is_relative_to(base) or not target.is_file():
            self.send_error_json(404, "cover not found")
            return
        data = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "image/jpeg")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "public, max-age=31536000, immutable")
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass

    def serve_audio(self, file_path: str) -> None:
        self.serve_media_file(file_path, cache_control="private, max-age=86400")

    def serve_media_file(self, file_path: str, cache_control: str = "private, max-age=86400") -> None:
        try:
            size = os.path.getsize(file_path)
        except OSError:
            self.send_error_json(404, "file missing")
            return

        mime = mimetypes.guess_type(file_path)[0] or "application/octet-stream"
        range_header = self.headers.get("Range")
        start, end = 0, size - 1
        status = HTTPStatus.OK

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
        self.send_header("Cache-Control", cache_control)
        if status == HTTPStatus.PARTIAL_CONTENT:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        if self.command == "HEAD":
            return

        with open(file_path, "rb") as fh:
            fh.seek(start)
            remaining = length
            while remaining > 0:
                chunk = fh.read(min(65536, remaining))
                if not chunk:
                    break
                try:
                    self.wfile.write(chunk)
                except (BrokenPipeError, ConnectionResetError, OSError):
                    return
                remaining -= len(chunk)


MAX_UPLOAD = 200 * 1024 * 1024
UPLOAD_DIR_NAME = "uploads"


def safe_filename(name: str) -> str:
    """Имя файла без путей и опасных символов."""
    name = os.path.basename((name or "").replace("\\", "/")).strip()
    name = re.sub(r"[\x00-\x1f]", "", name)
    name = re.sub(r"[^A-Za-z0-9._ \-()\[\]+,]", "_", name)
    name = name.strip(" .")
    return name or "track"


def unique_path(directory: Path, filename: str) -> Path:
    """Свободный путь в directory: name.ext, name (2).ext, ..."""
    target = directory / filename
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


def parse_multipart(body: bytes, content_type: str) -> tuple[dict, dict]:
    """Минимальный разбор multipart/form-data.

    Возвращает (fields, files): fields[name]=str, files[name]=(filename, mime, bytes).
    """
    fields: dict = {}
    files: dict = {}
    match = re.search(r'boundary="?([^";]+)"?', content_type or "")
    if not match:
        return fields, files
    boundary = match.group(1).encode("utf-8", "replace")
    delimiter = b"--" + boundary
    for part in body.split(delimiter):
        if not part or part in (b"--", b"--\r\n"):
            continue
        if part.startswith(b"--"):
            break
        part = part.lstrip(b"\r\n")
        if part.endswith(b"\r\n"):
            part = part[:-2]
        header_blob, sep, content = part.partition(b"\r\n\r\n")
        if not sep:
            continue
        if content.endswith(b"\r\n"):
            content = content[:-2]
        headers_raw = header_blob.decode("utf-8", "replace")
        name_match = re.search(r'name="([^"]*)"', headers_raw, re.I)
        if not name_match:
            continue
        name = name_match.group(1)
        filename_match = re.search(r'filename="([^"]*)"', headers_raw, re.I)
        mime_match = re.search(r'Content-Type:\s*([^\r\n]+)', headers_raw, re.I)
        mime = mime_match.group(1).strip() if mime_match else ""
        if filename_match is not None:
            files[name] = (filename_match.group(1), mime, content)
        else:
            fields[name] = content.decode("utf-8", "replace")
    return fields, files


def make_server(host: str = config.HOST, port: int = config.PORT) -> ThreadingHTTPServer:
    db.init()
    httpd = ThreadingHTTPServer((host, port), Handler)
    httpd.daemon_threads = True
    return httpd


def serve(host: str = config.HOST, port: int = config.PORT) -> None:
    httpd = make_server(host, port)
    actual_port = httpd.server_address[1]
    print(f"MyMusic: http://{host}:{actual_port}")
    print(f"Фонотека: {config.LIBRARY_DIR}")
    print("Ctrl+C — остановить")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nПока!")
    finally:
        httpd.server_close()
