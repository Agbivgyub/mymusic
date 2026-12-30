"""Слой работы с SQLite."""
from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from typing import Any, Iterable

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS tracks (
    id            INTEGER PRIMARY KEY,
    path          TEXT NOT NULL UNIQUE,
    title         TEXT NOT NULL,
    artist        TEXT NOT NULL DEFAULT '',
    album         TEXT NOT NULL DEFAULT '',
    album_artist  TEXT NOT NULL DEFAULT '',
    genre         TEXT NOT NULL DEFAULT '',
    year          TEXT NOT NULL DEFAULT '',
    track_no      TEXT NOT NULL DEFAULT '',
    disc_no       TEXT NOT NULL DEFAULT '',
    duration      REAL NOT NULL DEFAULT 0,
    size          INTEGER NOT NULL DEFAULT 0,
    mtime         REAL NOT NULL DEFAULT 0,
    bpm           REAL,
    energy        REAL,
    danceability  REAL,
    valence       REAL,
    brightness    REAL,
    flux          REAL,
    loudness      REAL,
    key_index     INTEGER,
    key_mode      INTEGER,
    features      BLOB,
    analyzed_at   REAL,
    cover         TEXT NOT NULL DEFAULT '',
    added_at      REAL NOT NULL DEFAULT 0,
    play_count    INTEGER NOT NULL DEFAULT 0,
    last_played   REAL,
    skip_count    INTEGER NOT NULL DEFAULT 0,
    liked         INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_tracks_artist ON tracks(artist);
CREATE INDEX IF NOT EXISTS idx_tracks_album  ON tracks(album);
CREATE INDEX IF NOT EXISTS idx_tracks_liked  ON tracks(liked);

CREATE TABLE IF NOT EXISTS plays (
    id       INTEGER PRIMARY KEY,
    track_id INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
    ts       REAL NOT NULL,
    seconds  REAL NOT NULL DEFAULT 0,
    completed INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_plays_ts ON plays(ts);

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);

-- --- аккаунты ---------------------------------------------------------
CREATE TABLE IF NOT EXISTS users (
    id             INTEGER PRIMARY KEY,
    username       TEXT NOT NULL,
    username_lower TEXT NOT NULL UNIQUE,
    display_name   TEXT NOT NULL DEFAULT '',
    password_hash  TEXT NOT NULL,
    is_admin       INTEGER NOT NULL DEFAULT 0,
    created_at     REAL NOT NULL,
    last_login     REAL
);

CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);
CREATE INDEX IF NOT EXISTS idx_sessions_expires ON sessions(expires_at);

-- Короткоживущие токены только для скачивания файлов. Нужны Android-
-- приложению: нативный загрузчик не всегда может прочитать HttpOnly-cookie
-- из WebView, поэтому получает отдельный токен и шлёт его в Authorization.
CREATE TABLE IF NOT EXISTS download_tokens (
    token_hash TEXT PRIMARY KEY,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_download_tokens_user ON download_tokens(user_id);
CREATE INDEX IF NOT EXISTS idx_download_tokens_expires ON download_tokens(expires_at);

CREATE TABLE IF NOT EXISTS user_likes (
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    track_id   INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
    created_at REAL NOT NULL,
    PRIMARY KEY (user_id, track_id)
);

CREATE INDEX IF NOT EXISTS idx_user_likes_track ON user_likes(track_id);

CREATE TABLE IF NOT EXISTS user_dislikes (
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    track_id   INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
    created_at REAL NOT NULL,
    PRIMARY KEY (user_id, track_id)
);

CREATE INDEX IF NOT EXISTS idx_user_dislikes_track ON user_dislikes(track_id);

CREATE TABLE IF NOT EXISTS user_plays (
    id        INTEGER PRIMARY KEY,
    user_id   INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    track_id  INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
    ts        REAL NOT NULL,
    seconds   REAL NOT NULL DEFAULT 0,
    completed INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_user_plays_user ON user_plays(user_id, ts);
CREATE INDEX IF NOT EXISTS idx_user_plays_track ON user_plays(track_id);

CREATE TABLE IF NOT EXISTS user_skips (
    id       INTEGER PRIMARY KEY,
    user_id  INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    track_id INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
    ts       REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_user_skips_user ON user_skips(user_id, ts);

-- --- запросы на скачивание между пользователями ----------------------
-- Фонотека общая, но запрос+подтверждение — явный шаг: получатель
-- соглашается, и только после accept трек отдаётся «для скачивания».
CREATE TABLE IF NOT EXISTS share_requests (
    id         INTEGER PRIMARY KEY,
    track_id   INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
    from_user  INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    to_user    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    note       TEXT NOT NULL DEFAULT '',
    status     TEXT NOT NULL DEFAULT 'pending',
    created_at REAL NOT NULL,
    resolved_at REAL
);

CREATE INDEX IF NOT EXISTS idx_share_to ON share_requests(to_user, status, created_at);
CREATE INDEX IF NOT EXISTS idx_share_from ON share_requests(from_user, status, created_at);
CREATE INDEX IF NOT EXISTS idx_share_track ON share_requests(track_id);

-- --- запросы добавить музыку на главный сервер -----------------------
-- Пользователь загружает файл (например, из своей офлайн-фонотеки);
-- запрос ждёт подтверждения администратора; после approve файл
-- кладётся в MYMUSIC_LIBRARY и запускается сканирование.
CREATE TABLE IF NOT EXISTS library_requests (
    id            INTEGER PRIMARY KEY,
    user_id       INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    status        TEXT NOT NULL DEFAULT 'pending',
    title         TEXT NOT NULL DEFAULT '',
    artist        TEXT NOT NULL DEFAULT '',
    album         TEXT NOT NULL DEFAULT '',
    note          TEXT NOT NULL DEFAULT '',
    original_name TEXT NOT NULL DEFAULT '',
    stored_path   TEXT NOT NULL DEFAULT '',
    size          INTEGER NOT NULL DEFAULT 0,
    created_at    REAL NOT NULL,
    resolved_at   REAL,
    admin_id      INTEGER,
    target_track_id INTEGER,
    error         TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_libreq_status ON library_requests(status, created_at);
CREATE INDEX IF NOT EXISTS idx_libreq_user ON library_requests(user_id, created_at);

-- --- видео ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS videos (
    id          INTEGER PRIMARY KEY,
    path        TEXT NOT NULL UNIQUE,
    title       TEXT NOT NULL,
    channel     TEXT NOT NULL DEFAULT '',
    source_url  TEXT NOT NULL DEFAULT '',
    duration    REAL NOT NULL DEFAULT 0,
    size        INTEGER NOT NULL DEFAULT 0,
    mtime       REAL NOT NULL DEFAULT 0,
    thumbnail   TEXT NOT NULL DEFAULT '',
    added_at    REAL NOT NULL DEFAULT 0,
    play_count  INTEGER NOT NULL DEFAULT 0,
    last_played REAL
);

CREATE INDEX IF NOT EXISTS idx_videos_added ON videos(added_at DESC);
"""

TRACK_FIELDS = [
    "path", "title", "artist", "album", "album_artist", "genre", "year",
    "track_no", "disc_no", "duration", "size", "mtime", "bpm", "energy",
    "danceability", "valence", "brightness", "flux", "loudness",
    "key_index", "key_mode", "features", "analyzed_at", "cover",
]

# Поля, которые отдаём наружу (без путей и бинарных данных).
PUBLIC_FIELDS = [
    "id", "title", "artist", "album", "album_artist", "genre", "year",
    "track_no", "disc_no", "duration", "bpm", "energy", "danceability",
    "valence", "brightness", "loudness", "key_index", "key_mode",
    "cover", "added_at", "play_count", "completed_plays", "last_played",
    "skip_count", "liked", "disliked",
]


def connect() -> sqlite3.Connection:
    config.ensure_dirs()
    conn = sqlite3.connect(config.DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init() -> None:
    with connect() as conn:
        conn.executescript(SCHEMA)


def get_track(conn: sqlite3.Connection, track_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM tracks WHERE id = ?", (track_id,)).fetchone()


def all_tracks(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM tracks ORDER BY artist, album, track_no").fetchall()


def _row_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    """Row -> dict. При одинаковых именах колонок побеждает последняя.

    В запросах ниже сначала идёт ``t.*`` (глобальные старые поля), затем
    вычисленные поля пользователя с теми же именами. dict сохраняет последнее
    значение, поэтому ``liked``/``play_count``/``last_played``/``skip_count``
    берутся из личного профиля.
    """
    if row is None:
        return None
    return dict(zip(row.keys(), tuple(row)))


def user_rows(conn: sqlite3.Connection, user_id: int) -> list[dict[str, Any]]:
    """Треки с лайками, историей и пропусками конкретного пользователя."""
    rows = conn.execute(
        """
        SELECT t.*,
               CASE WHEN ul.track_id IS NULL THEN 0 ELSE 1 END AS liked,
               CASE WHEN ud.track_id IS NULL THEN 0 ELSE 1 END AS disliked,
               COALESCE(up.play_count, 0) AS play_count,
               COALESCE(up.completed_plays, 0) AS completed_plays,
               up.last_played AS last_played,
               COALESCE(us.skip_count, 0) AS skip_count
        FROM tracks t
        LEFT JOIN user_likes ul
               ON ul.track_id = t.id AND ul.user_id = ?
        LEFT JOIN user_dislikes ud
               ON ud.track_id = t.id AND ud.user_id = ?
        LEFT JOIN (
            SELECT track_id, COUNT(*) AS play_count,
                   SUM(CASE WHEN completed = 1 THEN 1 ELSE 0 END) AS completed_plays,
                   MAX(ts) AS last_played
            FROM user_plays WHERE user_id = ? GROUP BY track_id
        ) up ON up.track_id = t.id
        LEFT JOIN (
            SELECT track_id, COUNT(*) AS skip_count
            FROM user_skips WHERE user_id = ? GROUP BY track_id
        ) us ON us.track_id = t.id
        ORDER BY t.artist, t.album, t.track_no
        """,
        (int(user_id), int(user_id), int(user_id), int(user_id)),
    ).fetchall()
    return [_row_dict(row) for row in rows if row is not None]


def user_priority_rows(conn: sqlite3.Connection, user_id: int) -> list[dict[str, Any]]:
    """Лёгкие строки для расчёта весов приоритета без аудио-признаков."""
    rows = conn.execute(
        """
        SELECT t.id, t.title, t.artist, t.album, t.track_no,
               CASE WHEN ul.track_id IS NULL THEN 0 ELSE 1 END AS liked,
               CASE WHEN ud.track_id IS NULL THEN 0 ELSE 1 END AS disliked,
               COALESCE(up.play_count, 0) AS play_count,
               COALESCE(up.completed_plays, 0) AS completed_plays,
               COALESCE(us.skip_count, 0) AS skip_count
        FROM tracks t
        LEFT JOIN user_likes ul
               ON ul.track_id = t.id AND ul.user_id = ?
        LEFT JOIN user_dislikes ud
               ON ud.track_id = t.id AND ud.user_id = ?
        LEFT JOIN (
            SELECT track_id, COUNT(*) AS play_count,
                   SUM(CASE WHEN completed = 1 THEN 1 ELSE 0 END) AS completed_plays
            FROM user_plays WHERE user_id = ? GROUP BY track_id
        ) up ON up.track_id = t.id
        LEFT JOIN (
            SELECT track_id, COUNT(*) AS skip_count
            FROM user_skips WHERE user_id = ? GROUP BY track_id
        ) us ON us.track_id = t.id
        ORDER BY t.artist, t.album, t.track_no
        """,
        (int(user_id), int(user_id), int(user_id), int(user_id)),
    ).fetchall()
    return [_row_dict(row) for row in rows if row is not None]


def user_track(conn: sqlite3.Connection, user_id: int,
               track_id: int) -> dict[str, Any] | None:
    rows = conn.execute(
        """
        SELECT t.*,
               CASE WHEN ul.track_id IS NULL THEN 0 ELSE 1 END AS liked,
               CASE WHEN ud.track_id IS NULL THEN 0 ELSE 1 END AS disliked,
               COALESCE(up.play_count, 0) AS play_count,
               COALESCE(up.completed_plays, 0) AS completed_plays,
               up.last_played AS last_played,
               COALESCE(us.skip_count, 0) AS skip_count
        FROM tracks t
        LEFT JOIN user_likes ul
               ON ul.track_id = t.id AND ul.user_id = ?
        LEFT JOIN user_dislikes ud
               ON ud.track_id = t.id AND ud.user_id = ?
        LEFT JOIN (
            SELECT track_id, COUNT(*) AS play_count,
                   SUM(CASE WHEN completed = 1 THEN 1 ELSE 0 END) AS completed_plays,
                   MAX(ts) AS last_played
            FROM user_plays WHERE user_id = ? GROUP BY track_id
        ) up ON up.track_id = t.id
        LEFT JOIN (
            SELECT track_id, COUNT(*) AS skip_count
            FROM user_skips WHERE user_id = ? GROUP BY track_id
        ) us ON us.track_id = t.id
        WHERE t.id = ?
        """,
        (int(user_id), int(user_id), int(user_id), int(user_id), int(track_id)),
    ).fetchone()
    return _row_dict(rows)


def public(row: sqlite3.Row) -> dict[str, Any]:
    data = {k: row[k] for k in PUBLIC_FIELDS if k in row.keys()}
    data["liked"] = bool(data.get("liked"))
    data["disliked"] = bool(data.get("disliked"))
    return data


def upsert_track(conn: sqlite3.Connection, values: dict[str, Any]) -> int:
    existing = conn.execute(
        "SELECT id FROM tracks WHERE path = ?", (values["path"],)
    ).fetchone()
    if existing:
        sets = ", ".join(f"{f} = ?" for f in TRACK_FIELDS)
        conn.execute(
            f"UPDATE tracks SET {sets} WHERE id = ?",
            [values.get(f) for f in TRACK_FIELDS] + [existing["id"]],
        )
        return int(existing["id"])
    cols = TRACK_FIELDS + ["added_at"]
    placeholders = ", ".join("?" for _ in cols)
    cur = conn.execute(
        f"INSERT INTO tracks ({', '.join(cols)}) VALUES ({placeholders})",
        [values.get(f) for f in TRACK_FIELDS] + [time.time()],
    )
    return int(cur.lastrowid)


def record_play(conn: sqlite3.Connection, user_id: int, track_id: int,
                seconds: float, completed: bool) -> None:
    conn.execute(
        "INSERT INTO user_plays (user_id, track_id, ts, seconds, completed) "
        "VALUES (?, ?, ?, ?, ?)",
        (int(user_id), int(track_id), time.time(), float(seconds),
         1 if completed else 0),
    )


def finish_play(conn: sqlite3.Connection, user_id: int, track_id: int,
                seconds: float, completed: bool) -> None:
    """Дозаполняет последнюю запись прослушивания длительностью/завершением."""
    row = conn.execute(
        "SELECT id FROM user_plays WHERE user_id = ? AND track_id = ? "
        "ORDER BY id DESC LIMIT 1",
        (int(user_id), int(track_id)),
    ).fetchone()
    if row is None:
        record_play(conn, user_id, track_id, seconds, completed)
        return
    conn.execute(
        "UPDATE user_plays SET seconds = ?, completed = ? WHERE id = ?",
        (float(seconds), 1 if completed else 0, int(row["id"])),
    )


def record_skip(conn: sqlite3.Connection, user_id: int, track_id: int) -> None:
    conn.execute(
        "INSERT INTO user_skips (user_id, track_id, ts) VALUES (?, ?, ?)",
        (int(user_id), int(track_id), time.time()),
    )


def set_liked(conn: sqlite3.Connection, user_id: int, track_id: int, liked: bool) -> None:
    if liked:
        conn.execute(
            "INSERT OR IGNORE INTO user_likes(user_id, track_id, created_at) "
            "VALUES (?, ?, ?)",
            (int(user_id), int(track_id), time.time()),
        )
        conn.execute(
            "DELETE FROM user_dislikes WHERE user_id = ? AND track_id = ?",
            (int(user_id), int(track_id)),
        )
    else:
        conn.execute(
            "DELETE FROM user_likes WHERE user_id = ? AND track_id = ?",
            (int(user_id), int(track_id)),
        )


def set_disliked(conn: sqlite3.Connection, user_id: int, track_id: int,
                 disliked: bool) -> None:
    if disliked:
        conn.execute(
            "INSERT OR IGNORE INTO user_dislikes(user_id, track_id, created_at) "
            "VALUES (?, ?, ?)",
            (int(user_id), int(track_id), time.time()),
        )
        conn.execute(
            "DELETE FROM user_likes WHERE user_id = ? AND track_id = ?",
            (int(user_id), int(track_id)),
        )
    else:
        conn.execute(
            "DELETE FROM user_dislikes WHERE user_id = ? AND track_id = ?",
            (int(user_id), int(track_id)),
        )


def meta_get(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def meta_set(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO meta(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


# --- запросы на скачивание -------------------------------------------------

def list_users(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT id, username, display_name, is_admin, created_at, last_login "
        "FROM users ORDER BY username_lower"
    ).fetchall()
    return [dict(row) for row in rows]


def create_share_request(conn: sqlite3.Connection, track_id: int, from_user: int,
                         to_user: int, note: str = "") -> int:
    cur = conn.execute(
        "INSERT INTO share_requests(track_id, from_user, to_user, note, status, created_at) "
        "VALUES (?, ?, ?, ?, 'pending', ?)",
        (int(track_id), int(from_user), int(to_user), note or "", time.time()),
    )
    return int(cur.lastrowid)


def get_share_request(conn: sqlite3.Connection, request_id: int) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM share_requests WHERE id = ?", (int(request_id),)
    ).fetchone()


def find_pending_share(conn: sqlite3.Connection, track_id: int,
                       from_user: int, to_user: int) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM share_requests WHERE track_id = ? AND from_user = ? "
        "AND to_user = ? AND status = 'pending'",
        (int(track_id), int(from_user), int(to_user)),
    ).fetchone()


def set_share_status(conn: sqlite3.Connection, request_id: int, status: str) -> None:
    conn.execute(
        "UPDATE share_requests SET status = ?, resolved_at = ? WHERE id = ?",
        (status, time.time(), int(request_id)),
    )


def list_share_requests(conn: sqlite3.Connection, user_id: int, direction: str) -> list[dict[str, Any]]:
    if direction == "incoming":
        where = "r.to_user = ?"
        params = (int(user_id),)
    else:
        where = "r.from_user = ?"
        params = (int(user_id),)
    rows = conn.execute(
        f"""
        SELECT r.*,
               t.title AS track_title, t.artist AS track_artist, t.album AS track_album,
               t.cover AS track_cover, t.duration AS track_duration,
               t.liked AS track_liked,
               sender.username AS from_username, sender.display_name AS from_display,
               recipient.username AS to_username, recipient.display_name AS to_display
        FROM share_requests r
        JOIN tracks t ON t.id = r.track_id
        JOIN users sender ON sender.id = r.from_user
        JOIN users recipient ON recipient.id = r.to_user
        WHERE {where}
        ORDER BY r.created_at DESC
        """,
        params,
    ).fetchall()
    return [dict(row) for row in rows]


def create_library_request(conn: sqlite3.Connection, user_id: int, *, title: str = "",
                           artist: str = "", album: str = "", note: str = "",
                           original_name: str = "", stored_path: str = "",
                           size: int = 0) -> int:
    cur = conn.execute(
        "INSERT INTO library_requests(user_id, status, title, artist, album, note, "
        "original_name, stored_path, size, created_at) "
        "VALUES (?, 'pending', ?, ?, ?, ?, ?, ?, ?, ?)",
        (int(user_id), title, artist, album, note, original_name, stored_path,
         int(size), time.time()),
    )
    return int(cur.lastrowid)


def get_library_request(conn: sqlite3.Connection, request_id: int) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM library_requests WHERE id = ?", (int(request_id),)
    ).fetchone()


def update_library_request(conn: sqlite3.Connection, request_id: int, **fields: Any) -> None:
    allowed = {
        "status", "title", "artist", "album", "note", "original_name",
        "stored_path", "size", "resolved_at", "admin_id", "target_track_id", "error",
    }
    sets = []
    params: list[Any] = []
    for key, value in fields.items():
        if key in allowed:
            sets.append(f"{key} = ?")
            params.append(value)
    if not sets:
        return
    params.append(int(request_id))
    conn.execute(f"UPDATE library_requests SET {', '.join(sets)} WHERE id = ?", params)


def list_library_requests(conn: sqlite3.Connection, user_id: int | None,
                          admin_all: bool = False) -> list[dict[str, Any]]:
    if admin_all:
        sql = ("SELECT r.*, u.username AS user_username, u.display_name AS user_display "
               "FROM library_requests r JOIN users u ON u.id = r.user_id "
               "ORDER BY r.created_at DESC")
        params: tuple = ()
    else:
        sql = ("SELECT r.*, u.username AS user_username, u.display_name AS user_display "
               "FROM library_requests r JOIN users u ON u.id = r.user_id "
               "WHERE r.user_id = ? ORDER BY r.created_at DESC")
        params = (int(user_id or 0),)
    return [dict(row) for row in conn.execute(sql, params).fetchall()]


# --- видео ------------------------------------------------------------

VIDEO_PUBLIC_FIELDS = [
    "id", "title", "channel", "source_url", "duration", "size",
    "thumbnail", "added_at", "play_count", "last_played",
]


def video_public(row: sqlite3.Row | dict[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    data = {k: row[k] for k in VIDEO_PUBLIC_FIELDS if k in row.keys()}
    return data


def list_videos(conn: sqlite3.Connection, q: str = "", limit: int = 500) -> list[dict[str, Any]]:
    sql = "SELECT * FROM videos"
    params: list[Any] = []
    if q:
        like = f"%{q.lower()}%"
        sql += " WHERE lower(title) LIKE ? OR lower(channel) LIKE ?"
        params.extend([like, like])
    sql += " ORDER BY added_at DESC, id DESC LIMIT ?"
    params.append(max(1, min(int(limit), 2000)))
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def get_video(conn: sqlite3.Connection, video_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM videos WHERE id = ?", (int(video_id),)).fetchone()


def get_video_by_path(conn: sqlite3.Connection, path: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM videos WHERE path = ?", (path,)).fetchone()


def upsert_video(conn: sqlite3.Connection, values: dict[str, Any]) -> int:
    existing = get_video_by_path(conn, values["path"])
    fields = ["path", "title", "channel", "source_url", "duration", "size",
              "mtime", "thumbnail"]
    if existing:
        sets = ", ".join(f"{f} = ?" for f in fields)
        conn.execute(
            f"UPDATE videos SET {sets} WHERE id = ?",
            [values.get(f, "") for f in fields] + [int(existing["id"])],
        )
        return int(existing["id"])
    cols = fields + ["added_at"]
    cur = conn.execute(
        f"INSERT INTO videos ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})",
        [values.get(f, "") for f in fields] + [time.time()],
    )
    return int(cur.lastrowid)


def delete_video(conn: sqlite3.Connection, video_id: int) -> bool:
    cur = conn.execute("DELETE FROM videos WHERE id = ?", (int(video_id),))
    return cur.rowcount > 0


def record_video_play(conn: sqlite3.Connection, video_id: int) -> None:
    conn.execute(
        "UPDATE videos SET play_count = play_count + 1, last_played = ? WHERE id = ?",
        (time.time(), int(video_id)),
    )
