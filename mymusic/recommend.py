"""Подборки, «Волна» и поиск похожих треков.

Похожесть считается по стандартизированному вектору аудиопризнаков
(темп, энергия, танцевальность, тональность, тембр MFCC).
"""
from __future__ import annotations

import math
import random
from typing import Iterable, Sequence

import numpy as np

from . import config


def _ranks(values: Sequence[float]) -> np.ndarray:
    arr = np.asarray(values, dtype=float)
    if arr.size <= 1:
        return np.zeros_like(arr)
    order = np.argsort(np.argsort(arr, kind="stable"), kind="stable")
    return order / (arr.size - 1)


def _weighted_sample(items: Sequence, weights: Sequence[float], k: int,
                     rng: random.Random | None = None) -> list:
    """Взвешенная выборка без повторов (Efraimidis—Spirakis)."""
    rnd = rng.random if rng is not None else random.random
    keyed = []
    for item, weight in zip(items, weights):
        w = max(float(weight), 1e-9)
        keyed.append((rnd() ** (1.0 / w), item))
    keyed.sort(key=lambda pair: pair[0], reverse=True)
    return [item for _, item in keyed[:k]]


def _features_of(row) -> np.ndarray | None:
    raw = row["features"]
    if not raw:
        return None
    return np.frombuffer(raw, dtype=np.float32)


def _row_value(row, key: str, default=0):
    try:
        value = row[key]
    except (KeyError, IndexError, TypeError):
        return default
    return default if value is None else value


def listen_confidence(row) -> float:
    """Уверенность в репутации трека по числу прослушиваний.

    Первые три прослушивания хрупкие: 1 -> 0.2, 2 -> 0.4, 3 -> 0.6,
    дальше 0.8 и 1.0. Без прослушиваний даже явная оценка почти не влияет.
    """
    plays = int(_row_value(row, "play_count", 0) or 0)
    if plays <= 0:
        return 0.1
    return min(1.0, 0.2 * plays)


def track_reputation(row) -> float:
    """Репутация трека для пользователя в диапазоне [-1, 1].

    Явные лайк/дизлайк и неявные полные прослушивания/скипы умножаются на
    confidence: пока истории мало, сигнал учитывается, но слабо.
    """
    confidence = listen_confidence(row)
    if _row_value(row, "liked", 0):
        explicit = 1.0
    elif _row_value(row, "disliked", 0):
        explicit = -1.0
    else:
        explicit = 0.0
    completed = int(_row_value(row, "completed_plays", 0) or 0)
    skips = int(_row_value(row, "skip_count", 0) or 0)
    implicit = 0.25 * min(completed, 5) / 5.0 - 0.35 * min(skips, 5) / 5.0
    return max(-1.0, min(1.0, (explicit + implicit) * confidence))


def reputation_affinity(rep: float) -> float:
    """Множитель веса трека в подборе/волне по его репутации."""
    rep = max(-1.0, min(1.0, float(rep or 0.0)))
    if rep >= 0.0:
        return 1.0 + 0.5 * rep
    return max(0.15, 1.0 + 0.85 * rep)


def user_priority_summary(rows: Sequence) -> dict:
    """Сводка весов приоритета треков для пользователя (для админки)."""
    rows = list(rows)
    total = len(rows)
    affinities: list[float] = []
    signal_affinities: list[float] = []
    liked = disliked = plays = completed = skips = 0
    with_signal = 0
    for row in rows:
        rep = track_reputation(row)
        affinity = reputation_affinity(rep)
        affinities.append(affinity)
        row_liked = bool(_row_value(row, "liked", 0))
        row_disliked = bool(_row_value(row, "disliked", 0))
        row_plays = int(_row_value(row, "play_count", 0) or 0)
        row_completed = int(_row_value(row, "completed_plays", 0) or 0)
        row_skips = int(_row_value(row, "skip_count", 0) or 0)
        liked += 1 if row_liked else 0
        disliked += 1 if row_disliked else 0
        plays += row_plays
        completed += row_completed
        skips += row_skips
        if row_liked or row_disliked or row_plays or row_skips:
            with_signal += 1
            signal_affinities.append(affinity)
    return {
        "tracks_total": total,
        "tracks_with_signal": with_signal,
        "liked": liked,
        "disliked": disliked,
        "plays": plays,
        "completed": completed,
        "skips": skips,
        "avg_affinity": round(sum(affinities) / total, 3) if total else 1.0,
        "avg_signal_affinity": (
            round(sum(signal_affinities) / len(signal_affinities), 3)
            if signal_affinities else 1.0
        ),
        "max_affinity": round(max(affinities), 3) if affinities else 1.0,
        "min_affinity": round(min(affinities), 3) if affinities else 1.0,
    }


def user_priority_tracks(rows: Sequence) -> list[dict]:
    """По каждому треку пользователя: уверенность, репутация и вес в волне."""
    result: list[dict] = []
    for row in rows:
        rep = track_reputation(row)
        affinity = reputation_affinity(rep)
        confidence = listen_confidence(row)
        plays = int(_row_value(row, "play_count", 0) or 0)
        completed = int(_row_value(row, "completed_plays", 0) or 0)
        skips = int(_row_value(row, "skip_count", 0) or 0)
        liked = bool(_row_value(row, "liked", 0))
        disliked = bool(_row_value(row, "disliked", 0))
        result.append({
            "id": int(row["id"]),
            "title": row.get("title") or "",
            "artist": row.get("artist") or "",
            "album": row.get("album") or "",
            "liked": liked,
            "disliked": disliked,
            "plays": plays,
            "completed": completed,
            "skips": skips,
            "confidence": round(confidence, 2),
            "reputation": round(rep, 3),
            "affinity": round(affinity, 3),
            "weight_percent": int(round(affinity * 100)),
            "has_signal": bool(liked or disliked or plays or skips),
        })
    result.sort(key=lambda item: (
        0 if item["has_signal"] else 1,
        -abs(item["reputation"]),
        -(item["plays"] + item["skips"]),
        (item["artist"] or "").lower(),
        (item["title"] or "").lower(),
    ))
    return result


class Recommender:
    def __init__(self, rows: Iterable):
        self.rows = [r for r in rows if r["features"]]
        self.ids = [int(r["id"]) for r in self.rows]
        self.index = {track_id: i for i, track_id in enumerate(self.ids)}
        if self.rows:
            matrix = np.vstack([_features_of(r) for r in self.rows])
            mean = matrix.mean(axis=0)
            std = matrix.std(axis=0)
            std[std < 1e-6] = 1.0
            self.matrix = (matrix - mean) / std
            norms = np.linalg.norm(self.matrix, axis=1, keepdims=True)
            norms[norms < 1e-9] = 1.0
            self.normalized = self.matrix / norms
        else:
            self.matrix = np.zeros((0, 0), dtype=np.float32)
            self.normalized = self.matrix

    # --- похожесть ---------------------------------------------------
    def similar(self, track_id: int, k: int = 25, exclude: set[int] | None = None) -> list[int]:
        exclude = exclude or set()
        i = self.index.get(track_id)
        if i is None or not len(self.ids):
            return []
        scores = self.normalized @ self.normalized[i]
        order = np.argsort(-scores)
        result: list[int] = []
        for j in order:
            tid = self.ids[int(j)]
            if tid == track_id or tid in exclude:
                continue
            result.append(tid)
            if len(result) >= k:
                break
        return result

    def centroid(self, track_ids: Sequence[int],
                 weights: Sequence[float] | None = None) -> np.ndarray | None:
        pairs = []
        for i, t in enumerate(track_ids):
            if t not in self.index:
                continue
            w = float(weights[i]) if weights and i < len(weights) else 1.0
            if w > 0:
                pairs.append((self.normalized[self.index[t]], w))
        if not pairs:
            return None
        vectors = np.vstack([vec for vec, _ in pairs])
        ws = np.array([w for _, w in pairs], dtype=float)
        vec = np.average(vectors, axis=0, weights=ws)
        norm = np.linalg.norm(vec)
        return vec / norm if norm > 1e-9 else vec

    def wave(self, seed_ids: Sequence[int], exclude: set[int] | None = None,
             limit: int = 25, reputation: dict[int, float] | None = None,
             seed_weights: Sequence[float] | None = None) -> list[int]:
        """Бесшовная очередь: ядро вокруг «семян» + немного исследования."""
        exclude = set(exclude or ())
        available = [tid for tid in self.ids if tid not in exclude]
        if not available:
            return []
        center = self.centroid([t for t in seed_ids if t in self.index],
                               weights=seed_weights)
        if center is None:
            return random.sample(available, min(limit, len(available)))

        scores = self.normalized @ center  # от -1 до 1
        rep = reputation or {}
        picks: list[int] = []
        remaining = available
        while remaining and len(picks) < limit:
            idx = [self.index[t] for t in remaining]
            sim = scores[idx]
            # 25% шанс «исследовать» — взять трек подальше, но не хаос.
            explore = np.array([random.random() < 0.22 for _ in remaining])
            weights = np.where(explore, 0.15 + 0.2 * (1.0 - sim), 0.08 + 2.6 * np.clip(sim, 0, None) ** 2)
            affinity = np.array([reputation_affinity(rep.get(t, 0.0)) for t in remaining])
            weights = weights * affinity
            take = min(6, len(remaining), limit - len(picks))
            chosen = _weighted_sample(remaining, weights.tolist(), take)
            picks.extend(chosen)
            chosen_set = set(chosen)
            remaining = [t for t in remaining if t not in chosen_set]
        return picks


# --- Автоматические подборки ---------------------------------------------

COLLECTIONS = [
    ("energy", "Энергия", "Драйв, мощность и плотный бит"),
    ("calm", "Спокойное", "Тише, ещё тише"),
    ("dance", "Танцевальное", "Ритм, под который хочется двигаться"),
    ("sad", "Грустное", "Меланхолия и тихая печаль"),
    ("happy", "Весёлое", "Мажор, свет и хорошее настроение"),
    ("night", "Ночное", "Для поздних прогулок и бессонницы"),
    ("morning", "Утро", "Мягкий старт дня"),
    ("focus", "Для работы", "Ровный фон без лишних эмоций"),
    ("fast", "Быстрое", "Высокий темп"),
    ("slow", "Медленное", "Не спеша"),
]


def _ranks_map(rows: Sequence) -> dict[str, np.ndarray]:
    return {
        "energy": _ranks([r["energy"] or 0.0 for r in rows]),
        "valence": _ranks([r["valence"] or 0.0 for r in rows]),
        "dance": _ranks([r["danceability"] or 0.0 for r in rows]),
        "brightness": _ranks([r["brightness"] or 0.0 for r in rows]),
        "bpm": _ranks([r["bpm"] or 0.0 for r in rows]),
        "flux": _ranks([r["flux"] or 0.0 for r in rows]),
    }


def _scores(key: str, ranks: dict[str, np.ndarray]) -> np.ndarray:
    e, v, d = ranks["energy"], ranks["valence"], ranks["dance"]
    b, t, f = ranks["brightness"], ranks["bpm"], ranks["flux"]
    if key == "energy":
        return 0.75 * e + 0.25 * f
    if key == "calm":
        return 0.8 * (1 - e) + 0.2 * (1 - f)
    if key == "dance":
        return 0.85 * d + 0.15 * e
    if key == "sad":
        return 0.6 * (1 - v) + 0.25 * (1 - e) + 0.15 * (1 - b)
    if key == "happy":
        return 0.75 * v + 0.25 * b
    if key == "night":
        return 0.5 * (1 - v) + 0.35 * (1 - e) + 0.15 * (1 - b)
    if key == "morning":
        return 0.55 * v + 0.3 * (1 - np.abs(e - 0.45) * 2) + 0.15 * b
    if key == "focus":
        # Фон для работы: тихо, ровно, без плотного бита и резких всплесков.
        # Танцевальность здесь скорее мешает, поэтому входит с минусом.
        return (
            0.35 * (1 - e)
            + 0.25 * (1 - f)
            + 0.15 * (1 - d)
            + 0.10 * (1 - b)
            + 0.15 * (1 - t)
        )
    if key == "fast":
        return 0.9 * t
    if key == "slow":
        return 0.9 * (1 - t)
    return np.zeros(len(e))


# Порог «спокойного фона» для подборки «Для работы». Значения признаков
# абсолютные, поэтому фильтр не зависит от размера библиотеки.
FOCUS_ENERGY_MAX = 0.84
FOCUS_BPM_MAX = 132


def _selection_order(key: str, analyzed: Sequence, ranks: dict[str, np.ndarray],
                     limit: int, rng: random.Random | None = None) -> list[int]:
    """Порядок треков для подборки.

    Без rng результат детерминированный (сначала по оценке, затем по id).
    С rng (его задаёт seed с сервера) подборка каждый раз собирается заново:
    треки выбираются взвешенно из верхушки по настроению и перемешиваются,
    но превью на главной и открытая подборка совпадают для одного seed.
    """
    scores = _scores(key, ranks)
    pool = list(range(len(analyzed)))
    if key == "focus":
        calm = [
            i for i, row in enumerate(analyzed)
            if (row["energy"] or 0.0) <= FOCUS_ENERGY_MAX
            and (row["bpm"] or 0.0) <= FOCUS_BPM_MAX
        ]
        if len(calm) >= limit:
            pool = calm
    pool.sort(key=lambda i: (-float(scores[i]), int(analyzed[i]["id"])))
    if rng is None:
        return pool[:limit]

    # Берём только верхнюю часть по оценке настроения, чтобы подборка
    # оставалась «энергичной»/«танцевальной»/и т. п., но не была застывшей.
    candidate_count = min(len(pool), max(limit * 3, limit))
    candidates = pool[:candidate_count]
    weights = [1.0 / ((rank + 1) ** 1.15) for rank in range(len(candidates))]
    chosen = _weighted_sample(candidates, weights, limit, rng=rng)
    rng.shuffle(chosen)
    return chosen


def _genre_name(row) -> str:
    genre = (row["genre"] or "").strip()
    if not genre:
        return ""
    main = genre.split(",")[0].split(";")[0].split("/")[0].strip()
    return main if main and len(main) <= 30 else ""


def auto_collections(rows: Sequence, size: int | None = None,
                     seed: int | None = None) -> list[dict]:
    analyzed = [r for r in rows if r["features"] and r["energy"] is not None]
    if not analyzed:
        return []
    size = size or config.COLLECTION_SIZE
    ranks = _ranks_map(analyzed)
    # В маленькой библиотеке не показываем все треки в каждой подборке.
    limit = min(size, max(1, int(len(analyzed) * 0.6)))
    rng = random.Random(seed) if seed is not None else None
    result = []
    for key, title, description in COLLECTIONS:
        chosen = _selection_order(key, analyzed, ranks, limit, rng=rng)
        track_ids = [int(analyzed[i]["id"]) for i in chosen]
        result.append({
            "key": key,
            "title": title,
            "description": description,
            "count": len(track_ids),
            "track_ids": track_ids,
        })
    return result


def genre_collections(rows: Sequence, size: int | None = None) -> list[dict]:
    size = size or config.COLLECTION_SIZE
    groups: dict[str, list] = {}
    for row in rows:
        main = _genre_name(row)
        if not main:
            continue
        groups.setdefault(main, []).append(row)
    result = []
    for genre, items in sorted(groups.items(), key=lambda kv: len(kv[1]), reverse=True):
        if len(items) < 3:
            continue
        items.sort(key=lambda r: int(r["id"]))
        track_ids = [int(r["id"]) for r in items[:size]]
        result.append({
            "key": f"genre:{genre}",
            "title": genre,
            "description": f"{len(items)} треков этого жанра",
            "count": len(track_ids),
            "track_ids": track_ids,
        })
    return result[:20]


def new_collection(rows: Sequence, size: int | None = None) -> dict:
    """Подборка «Новое»: последние добавленные треки (по умолчанию 20)."""
    size = size or config.NEW_COLLECTION_SIZE
    ordered = sorted(
        rows,
        key=lambda r: (float(r["added_at"] or 0), int(r["id"])),
        reverse=True,
    )[:size]
    track_ids = [int(r["id"]) for r in ordered]
    return {
        "key": "new",
        "title": "Новое",
        "description": f"Последние {len(track_ids)} новых треков — оцените, что нравится",
        "count": len(track_ids),
        "track_ids": track_ids,
    }


def build_collection(rows: Sequence, key: str, size: int | None = None,
                     seed: int | None = None) -> dict | None:
    size = size or config.COLLECTION_SIZE
    if key == "new":
        return new_collection(rows)
    if key.startswith("genre:"):
        genre = key.split(":", 1)[1].lower()
        items = [r for r in rows if _genre_name(r).lower() == genre]
        if not items:
            return None
        items.sort(key=lambda r: int(r["id"]))
        return {
            "key": key,
            "title": key.split(":", 1)[1],
            "description": f"{len(items)} треков этого жанра",
            "count": min(size, len(items)),
            "track_ids": [int(r["id"]) for r in items[:size]],
        }
    for collection in auto_collections(rows, size, seed=seed):
        if collection["key"] == key:
            return collection
    return None
