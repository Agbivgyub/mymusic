"""Аккаунты MyMusic: пароли, сессии, cookie и защита от перебора.

Используется только стандартная библиотека. Все запросы к базе —
параметризованные; имена и пароли дополнительно проверяются по формату,
поэтому SQL-инъекция через логин или регистрацию невозможна.

Пароли хранятся как PBKDF2-HMAC-SHA256 с индивидуальной солью.
Токен сессии существует в открытом виде только в cookie браузера,
в базе лежит его SHA-256 — утечка базы не даёт войти по украденным токенам.
"""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import sqlite3
import threading
import time
from typing import Any

COOKIE_NAME = "mymusic_session"
SESSION_TTL = 30 * 24 * 60 * 60
PBKDF2_ITERATIONS = 240_000
SALT_BYTES = 16
TOKEN_BYTES = 32

USERNAME_RE = re.compile(r"^[^\W\d_][\w.-]{2,31}$", re.UNICODE)
MIN_PASSWORD = 8
MAX_PASSWORD = 200
MAX_DISPLAY = 64

# --- защита от перебора ----------------------------------------------------
_ATTEMPTS: dict[str, list[float]] = {}
_ATTEMPTS_LOCK = threading.Lock()
_LAST_SWEEP = 0.0
MAX_FAILURES = 8
FAILURE_WINDOW = 5 * 60


def _sweep(now: float) -> None:
    """Редко убирает просроченные записи, чтобы словарь не рос бесконечно.

    Вызывается под ``_ATTEMPTS_LOCK``. Уникальные имена при попытках входа
    создают по ключу на попытку, поэтому старые ключи нужно вычищать.
    """
    global _LAST_SWEEP
    if now - _LAST_SWEEP < FAILURE_WINDOW:
        return
    _LAST_SWEEP = now
    dead = [key for key, stamps in _ATTEMPTS.items()
            if not stamps or now - stamps[-1] >= FAILURE_WINDOW]
    for key in dead:
        _ATTEMPTS.pop(key, None)


class AuthError(Exception):
    """Ошибка входа/регистрации с HTTP-кодом для ответа."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def _clean_text(value: Any) -> str:
    text = str(value or "").strip()
    return "".join(ch for ch in text if ch >= " " and ch != "\x7f")


def validate_username(value: Any) -> str:
    username = _clean_text(value)
    if not USERNAME_RE.fullmatch(username):
        raise AuthError(
            "Имя: 3–32 символа, начинается с буквы; можно буквы, цифры, точку, "
            "дефис и подчёркивание.",
            400,
        )
    return username


def validate_password(value: Any) -> str:
    password = str(value or "")
    if len(password) < MIN_PASSWORD:
        raise AuthError(f"Пароль должен быть не короче {MIN_PASSWORD} символов.", 400)
    if len(password) > MAX_PASSWORD:
        raise AuthError(f"Пароль слишком длинный (максимум {MAX_PASSWORD} символов).", 400)
    if password != password.strip():
        raise AuthError("Пароль не должен начинаться или заканчиваться пробелом.", 400)
    return password


def _display_name(value: Any, fallback: str) -> str:
    name = _clean_text(value)[:MAX_DISPLAY] or fallback
    return name


# --- пароли ----------------------------------------------------------------

def hash_password(password: str, salt: bytes | None = None,
                  iterations: int = PBKDF2_ITERATIONS) -> str:
    salt = salt or secrets.token_bytes(SALT_BYTES)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"pbkdf2_sha256${iterations}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algorithm, iterations, salt_hex, digest_hex = stored.split("$", 3)
        if algorithm != "pbkdf2_sha256":
            return False
        rounds = int(iterations)
        if rounds < 10_000 or rounds > 2_000_000:
            return False
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(digest_hex)
    except (ValueError, AttributeError):
        return False
    actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, rounds)
    return hmac.compare_digest(actual, expected)


_DUMMY_HASH: str | None = None
_DUMMY_LOCK = threading.Lock()


def _dummy_hash() -> str:
    """Хеш-пустышка: вход с несуществующим именем занимает столько же времени."""
    global _DUMMY_HASH
    with _DUMMY_LOCK:
        if _DUMMY_HASH is None:
            _DUMMY_HASH = hash_password("mymusic-dummy-password")
        return _DUMMY_HASH


# Простые слова латиницей: такой пароль легко продиктовать по телефону
# пожилому человеку и легко набрать на клавиатуре телефона.
PASSWORD_WORDS = (
    "kot", "dom", "les", "more", "reka", "zima", "leto", "vesna", "osen",
    "solnce", "luna", "zvezda", "muzyka", "pesnya", "gitara", "roza",
    "list", "sneg", "dozhd", "veter", "gora", "pole", "sad", "med", "chai",
    "kofe", "tort", "oblako", "bereza", "rybka",
)


def generate_password() -> str:
    """Пароль вида ``kofe-4821``: не короче 8 символов и без сложных знаков."""
    word = secrets.choice(PASSWORD_WORDS)
    digits = secrets.randbelow(9000) + 1000
    return f"{word}-{digits}"


def set_password(conn: sqlite3.Connection, user_id: int, password: Any) -> str:
    """Задаёт новый пароль пользователю и возвращает его в открытом виде."""
    password = validate_password(password)
    conn.execute(
        "UPDATE users SET password_hash = ? WHERE id = ?",
        (hash_password(password), int(user_id)),
    )
    return password


# --- пользователи ----------------------------------------------------------

def get_user(conn: sqlite3.Connection, user_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM users WHERE id = ?", (int(user_id),)).fetchone()


def find_user(conn: sqlite3.Connection, username: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM users WHERE username_lower = ?", (username.casefold(),)
    ).fetchone()


# Регистрация сериализуется: иначе две одновременные заявки могли бы
# обе увидеть «пользователей ещё нет» и стать администраторами.
_CREATE_LOCK = threading.Lock()


def create_user(conn: sqlite3.Connection, username: Any, password: Any,
                display_name: Any = None) -> sqlite3.Row:
    username = validate_username(username)
    password = validate_password(password)
    name = _display_name(display_name, username)
    now = time.time()
    password_hash = hash_password(password)

    with _CREATE_LOCK:
        first_user = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0
        try:
            cur = conn.execute(
                "INSERT INTO users(username, username_lower, display_name, password_hash, "
                "is_admin, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (username, username.casefold(), name, password_hash,
                 1 if first_user else 0, now),
            )
        except sqlite3.IntegrityError:
            raise AuthError("Такое имя уже занято.", 409) from None

        user_id = int(cur.lastrowid)
        if first_user:
            # Первый аккаунт забирает лайки и историю, накопленные до введения
            # аккаунтов. Остальные пользователи начинают с чистого профиля.
            claim_legacy_data(conn, user_id)
        conn.commit()
    return get_user(conn, user_id)


def claim_legacy_data(conn: sqlite3.Connection, user_id: int) -> None:
    now = time.time()
    conn.execute(
        "INSERT OR IGNORE INTO user_likes(user_id, track_id, created_at) "
        "SELECT ?, id, ? FROM tracks WHERE liked = 1",
        (user_id, now),
    )
    conn.execute(
        "INSERT INTO user_plays(user_id, track_id, ts, seconds, completed) "
        "SELECT ?, track_id, ts, seconds, completed FROM plays",
        (user_id,),
    )
    conn.execute(
        "INSERT INTO user_skips(user_id, track_id, ts) "
        "SELECT ?, id, ? FROM tracks WHERE skip_count > 0",
        (user_id, now),
    )


def authenticate(conn: sqlite3.Connection, username: Any, password: Any) -> sqlite3.Row | None:
    username = _clean_text(username)[:64]
    password = str(password or "")
    user = find_user(conn, username) if username else None
    stored = user["password_hash"] if user else _dummy_hash()
    if not verify_password(password, stored):
        return None
    return user


def public_user(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {
        "id": int(row["id"]),
        "username": row["username"],
        "display_name": row["display_name"] or row["username"],
        "is_admin": bool(row["is_admin"]),
        "created_at": row["created_at"],
    }


# --- сессии ----------------------------------------------------------------

def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_session(conn: sqlite3.Connection, user_id: int,
                   ttl: int = SESSION_TTL) -> str:
    token = secrets.token_urlsafe(TOKEN_BYTES)
    now = time.time()
    conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (now,))
    conn.execute(
        "INSERT INTO sessions(token_hash, user_id, created_at, expires_at) "
        "VALUES (?, ?, ?, ?)",
        (_token_hash(token), int(user_id), now, now + ttl),
    )
    return token


def lookup_session(conn: sqlite3.Connection, token: str) -> sqlite3.Row | None:
    if not token or len(token) > 200:
        return None
    return conn.execute(
        "SELECT u.* FROM sessions s JOIN users u ON u.id = s.user_id "
        "WHERE s.token_hash = ? AND s.expires_at > ?",
        (_token_hash(token), time.time()),
    ).fetchone()


def delete_session(conn: sqlite3.Connection, token: str) -> None:
    if token:
        conn.execute("DELETE FROM sessions WHERE token_hash = ?", (_token_hash(token),))


# --- токены скачивания -----------------------------------------------------

DOWNLOAD_TOKEN_TTL = 7 * 24 * 60 * 60


def create_download_token(conn: sqlite3.Connection, user_id: int,
                          ttl: int = DOWNLOAD_TOKEN_TTL) -> str:
    """Отдельный токен только для /api/audio и /api/cover.

    Он не даёт доступа к лайкам, истории или настройкам, поэтому его можно
    передать нативному загрузчику Android, не раскрывая cookie входа.
    """
    token = secrets.token_urlsafe(TOKEN_BYTES)
    now = time.time()
    conn.execute("DELETE FROM download_tokens WHERE expires_at <= ?", (now,))
    conn.execute(
        "INSERT INTO download_tokens(token_hash, user_id, created_at, expires_at) "
        "VALUES (?, ?, ?, ?)",
        (_token_hash(token), int(user_id), now, now + ttl),
    )
    return token


def lookup_download_token(conn: sqlite3.Connection, token: str) -> sqlite3.Row | None:
    if not token or len(token) > 200:
        return None
    return conn.execute(
        "SELECT u.* FROM download_tokens d JOIN users u ON u.id = d.user_id "
        "WHERE d.token_hash = ? AND d.expires_at > ?",
        (_token_hash(token), time.time()),
    ).fetchone()


def bearer_token(headers) -> str:
    value = headers.get("Authorization") or ""
    if value.lower().startswith("bearer "):
        return value[7:].strip()
    return ""


def parse_cookies(header: str | None) -> dict[str, str]:
    result: dict[str, str] = {}
    for part in (header or "").split(";"):
        name, sep, value = part.strip().partition("=")
        if sep and name:
            result[name.strip()] = value.strip()
    return result


def session_token(headers) -> str:
    return parse_cookies(headers.get("Cookie")).get(COOKIE_NAME, "")


def set_cookie_header(token: str, ttl: int = SESSION_TTL) -> str:
    return (f"{COOKIE_NAME}={token}; Path=/; Max-Age={int(ttl)}; "
            "HttpOnly; SameSite=Lax")


def clear_cookie_header() -> str:
    return (f"{COOKIE_NAME}=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax")


# --- перебор паролей -------------------------------------------------------

def check_rate_limit(*keys: str) -> int:
    """Возвращает секунды ожидания или 0, если попытки ещё разрешены."""
    now = time.time()
    wait = 0
    with _ATTEMPTS_LOCK:
        _sweep(now)
        for key in keys:
            recent = [stamp for stamp in _ATTEMPTS.get(key, ())
                      if now - stamp < FAILURE_WINDOW]
            if recent:
                _ATTEMPTS[key] = recent
            else:
                _ATTEMPTS.pop(key, None)
            if len(recent) >= MAX_FAILURES:
                wait = max(wait, int(FAILURE_WINDOW - (now - recent[0])) + 1)
    return wait


def note_failure(*keys: str) -> None:
    now = time.time()
    with _ATTEMPTS_LOCK:
        for key in keys:
            _ATTEMPTS.setdefault(key, []).append(now)


def clear_failures(*keys: str) -> None:
    with _ATTEMPTS_LOCK:
        for key in keys:
            _ATTEMPTS.pop(key, None)
