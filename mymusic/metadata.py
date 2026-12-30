"""Авто-определение исполнителя/названия.

Сначала применяются безопасные локальные эвристики (перепутанные
поля, имя канала YouTube вместо исполнителя, «Исполнитель - Название»
в одном поле). Для спорных случаев можно спросить интернет (iTunes
Search API, без ключа).
"""
from __future__ import annotations

import json
import re
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from . import config, library

ITUNES_SEARCH = "https://itunes.apple.com/search"
USER_AGENT = "MyMusic/1.0 (+local metadata fix)"

# Признаки того, что в поле artist записан канал/лейбл, а не исполнитель.
_CHANNEL_MARKERS = (
    "live sessions", "autoradio", "official", "channel", "records",
    "music video", "tv", "hits", "topic", "promo", "label", "production",
    "vevo", "release", "sound", "studio", "clips", "video", "music",
)


def _norm(text: str) -> str:
    text = (text or "").strip().lower()
    text = re.sub(r"\s+", " ", text)
    return text


def _looks_like_channel(artist: str) -> bool:
    a = _norm(artist)
    if not a:
        return False
    return any(marker in a for marker in _CHANNEL_MARKERS)


def _clean_artist_name(name: str) -> str:
    name = (name or "").strip()
    # "ДДТ" / "Ддт" — нормализуем капитализацию аккуратно через library
    return library._clean_artist(name) or name


def _parse_dash(text: str) -> tuple[str, str]:
    return library._parse_filename(text)


def local_fix(row: dict[str, Any]) -> dict[str, str] | None:
    """Возвращает предложенный фикс {'artist':..., 'title':...} или None."""
    title = (row.get("title") or "").strip()
    artist = (row.get("artist") or "").strip()
    path = str(row.get("path") or "")
    stem = Path(path).stem if path else title

    if not title and not artist:
        return None

    # 1) Оба поля заполнены, но title содержит "Исполнитель - Название",
    #    а artist похож на канал/лейбл/YouTube uploader.
    a_from_title, t_from_title = _parse_dash(title)
    if a_from_title and t_from_title and artist:
        if _looks_like_channel(artist) or _norm(artist) == _norm(title):
            return {"artist": _clean_artist_name(a_from_title), "title": t_from_title}

    # 2) artist содержит "Исполнитель - Название", а title выглядит как название/дубль.
    a_from_artist, t_from_artist = _parse_dash(artist)
    if a_from_artist and t_from_artist:
        # если title пустой/дублирует artist/похож на хвост
        if not title or _norm(title) == _norm(artist) or _norm(title) == _norm(t_from_artist):
            return {"artist": _clean_artist_name(a_from_artist), "title": t_from_artist}
        # если title равен распарсенному artist (поля перепутаны)
        if _norm(title) == _norm(a_from_artist):
            return {"artist": _clean_artist_name(a_from_artist), "title": t_from_artist}

    # 3) artist пустой, но в title/имени файла есть "Исполнитель - Название".
    if not artist:
        a, t = _parse_dash(title)
        if not a:
            a, t = _parse_dash(stem)
        if a and t:
            return {"artist": _clean_artist_name(a), "title": t}

    # 3b) title без разделителя, но artist содержит "A - B" (поля перепутаны),
    #     и имя файла подтверждает ту же структуру.
    if artist and title and " - " not in title and (" - " in artist or " — " in artist or " – " in artist):
        a_file, t_file = _parse_dash(stem)
        # filename: MONTAGEM BRAVO - MC TALIBÃ - ZXKAI => parser gives (MC TALIBÃ - ZXKAI, MONTAGEM BRAVO)
        # что значит поля перепутаны: artist=MC TALIBÃ - ZXKAI, title=MONTAGEM BRAVO
        if a_file and t_file:
            if _norm(title) == _norm(t_file) and _norm(artist) == _norm(a_file):
                # парсер filename тоже перепутал (неуверенно) - не трогаем
                pass
            elif _norm(title) == _norm(a_file) and _norm(artist) == _norm(t_file):
                return {"artist": _clean_artist_name(a_file), "title": t_file}
        # если artist выглядит как "Исполнитель - Название", а title — это название
        a_a, t_a = _parse_dash(artist)
        if a_a and t_a and _norm(title) == _norm(a_a):
            # title совпадает с "исполнителем" из поля artist => вероятно swap
            return {"artist": _clean_artist_name(a_a), "title": t_a}

    # 4) Поля перепутаны целиком: filename даёт обратный split.
    a_file, t_file = _parse_dash(stem)
    if a_file and t_file and artist and title:
        # filename: "Artist - Title" но в базе artist==title_part and title==artist_part
        if _norm(artist) == _norm(t_file) and _norm(title) == _norm(a_file):
            return {"artist": _clean_artist_name(a_file), "title": t_file}
        # artist выглядит как название (совпадает с t_file) а title как исполнитель
        if _norm(artist) == _norm(t_file) and _norm(title) != _norm(t_file):
            # только если title похож на имя исполнителя (короткий, без типичных слов названия)
            if len(title) <= 40 and " - " not in title:
                return {"artist": _clean_artist_name(title), "title": artist}

    # 5) title и artist одинаковые, но filename можно распарсить.
    if artist and title and _norm(artist) == _norm(title):
        a, t = _parse_dash(stem)
        if a and t:
            return {"artist": _clean_artist_name(a), "title": t}
        # хотя бы очистим дубль: оставить title, artist пустым не хотим
        return None

    return None


def _itunes_lookup(query: str, *, limit: int = 5, timeout: float = 8.0) -> list[dict[str, Any]]:
    params = urllib.parse.urlencode({
        "term": query,
        "entity": "song",
        "limit": str(limit),
    })
    url = ITUNES_SEARCH + "?" + params
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8", "replace"))
    results = data.get("results") or []
    out = []
    for item in results:
        artist = str(item.get("artistName") or "").strip()
        title = str(item.get("trackName") or "").strip()
        if artist and title:
            out.append({
                "artist": artist,
                "title": title,
                "collection": str(item.get("collectionName") or "").strip(),
            })
    return out


def _score_match(query: str, candidate: dict[str, str]) -> float:
    q = _norm(query)
    a = _norm(candidate.get("artist", ""))
    t = _norm(candidate.get("title", ""))
    hay = f"{a} - {t}"
    if not q or not hay.strip(" -"):
        return 0.0
    # простая оценка: доля токенов запроса, найденных в кандидате
    q_tokens = [tok for tok in re.findall(r"[\w']+", q, re.UNICODE) if len(tok) > 1]
    if not q_tokens:
        return 0.0
    hay_tokens = set(re.findall(r"[\w']+", hay, re.UNICODE))
    hit = sum(1 for tok in q_tokens if tok in hay_tokens)
    score = hit / len(q_tokens)
    # бонус за близость длины
    if q == _norm(t) or q == _norm(f"{a} {t}") or q == _norm(f"{t} {a}"):
        score += 0.3
    return score


def online_fix(row: dict[str, Any], *, timeout: float = 8.0) -> dict[str, str] | None:
    """Пробует определить исполнителя/название через iTunes Search."""
    title = (row.get("title") or "").strip()
    artist = (row.get("artist") or "").strip()
    path = str(row.get("path") or "")
    stem = Path(path).stem if path else ""

    # Формируем запрос: предпочитаем распарсенное имя файла, потом title.
    queries = []
    a_file, t_file = _parse_dash(stem)
    if a_file and t_file:
        queries.append(f"{a_file} {t_file}")
    if title and (not artist or _looks_like_channel(artist) or _norm(title) == _norm(artist)):
        a_t, t_t = _parse_dash(title)
        if a_t and t_t:
            queries.append(f"{a_t} {t_t}")
        else:
            queries.append(title)
    elif artist and title:
        queries.append(f"{artist} {title}")
    elif title:
        queries.append(title)

    # убираем дубли, пустые, слишком короткие
    seen = set()
    clean = []
    for q in queries:
        q = re.sub(r"\s+", " ", q).strip()
        k = _norm(q)
        if len(k) < 3 or k in seen:
            continue
        seen.add(k)
        clean.append(q)
    if not clean:
        return None

    best = None
    best_score = 0.0
    for q in clean[:2]:
        try:
            results = _itunes_lookup(q, limit=5, timeout=timeout)
        except Exception:
            continue
        for cand in results:
            score = _score_match(q, cand)
            # небольшое преимущество если артист/название осмысленно отличаются
            if score > best_score:
                best_score = score
                best = cand
        if best_score >= 0.75:
            break
        time.sleep(0.2)

    if not best or best_score < 0.55:
        return None

    new_artist = best["artist"].strip()
    new_title = best["title"].strip()
    if not new_artist or not new_title:
        return None

    # Не затираем хорошее вручную выставленное поле бессмыслицей.
    if artist and not _looks_like_channel(artist) and _norm(artist) != _norm(title):
        # если онлайн дал того же артиста (по нормализации) — можно обновить title
        if _norm(new_artist) == _norm(artist):
            return {"artist": artist, "title": new_title}
        # иначе не уверены
        # но если локально было явно плохо (artist==title) — выше бы сработало
        return None

    return {"artist": new_artist, "title": new_title}


def propose_fix(row: dict[str, Any], *, use_online: bool = False) -> dict[str, str] | None:
    """Локальная эвристика, затем (опционально) интернет."""
    fix = local_fix(row)
    if fix:
        return fix
    if use_online:
        return online_fix(row)
    return None


def apply_fixes(conn, *, use_online: bool = False, apply: bool = False,
                limit: int | None = None, only_ids: set[int] | None = None) -> list[dict[str, Any]]:
    """Находит и (опционально) применяет фиксы метаданных.

    Возвращает список предложений/применённых изменений.
    """
    rows = conn.execute(
        "SELECT id, title, artist, album, path FROM tracks ORDER BY id"
    ).fetchall()
    changes: list[dict[str, Any]] = []
    for row in rows:
        row = dict(row)
        tid = int(row["id"])
        if only_ids is not None and tid not in only_ids:
            continue
        fix = propose_fix(row, use_online=use_online)
        if not fix:
            continue
        new_artist = (fix.get("artist") or row.get("artist") or "").strip()
        new_title = (fix.get("title") or row.get("title") or "").strip()
        if not new_title:
            continue
        if _norm(new_artist) == _norm(row.get("artist") or "") and _norm(new_title) == _norm(row.get("title") or ""):
            continue
        change = {
            "id": tid,
            "path": row.get("path") or "",
            "old_artist": row.get("artist") or "",
            "old_title": row.get("title") or "",
            "artist": new_artist,
            "title": new_title,
        }
        changes.append(change)
        if apply:
            conn.execute(
                "UPDATE tracks SET artist = ?, title = ? WHERE id = ?",
                (new_artist, new_title, tid),
            )
        if limit is not None and len(changes) >= limit:
            break
    if apply and changes:
        conn.commit()
    return changes
