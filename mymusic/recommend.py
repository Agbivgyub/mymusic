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


def _weighted_sample(items: Sequence, weights: Sequence[float], k: int) -> list:
    """Взвешенная выборка без повторов (Efraimidis—Spirakis)."""
    keyed = []
    for item, weight in zip(items, weights):
        w = max(float(weight), 1e-9)
        keyed.append((random.random() ** (1.0 / w), item))
    keyed.sort(key=lambda pair: pair[0], reverse=True)
    return [item for _, item in keyed[:k]]


def _features_of(row) -> np.ndarray | None:
    raw = row["features"]
    if not raw:
        return None
    return np.frombuffer(raw, dtype=np.float32)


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

    def centroid(self, track_ids: Sequence[int]) -> np.ndarray | None:
        vectors = [self.normalized[self.index[t]] for t in track_ids if t in self.index]
        if not vectors:
            return None
        vec = np.mean(vectors, axis=0)
        norm = np.linalg.norm(vec)
        return vec / norm if norm > 1e-9 else vec

    def wave(self, seed_ids: Sequence[int], exclude: set[int] | None = None,
             limit: int = 25) -> list[int]:
        """Бесшовная очередь: ядро вокруг «семян» + немного исследования."""
        exclude = set(exclude or ())
        available = [tid for tid in self.ids if tid not in exclude]
        if not available:
            return []
        center = self.centroid([t for t in seed_ids if t in self.index])
        if center is None:
            return random.sample(available, min(limit, len(available)))

        scores = self.normalized @ center  # от -1 до 1
        picks: list[int] = []
        remaining = available
        while remaining and len(picks) < limit:
            idx = [self.index[t] for t in remaining]
            sim = scores[idx]
            # 25% шанс «исследовать» — взять трек подальше, но не хаос.
            explore = np.array([random.random() < 0.22 for _ in remaining])
            weights = np.where(explore, 0.15 + 0.2 * (1.0 - sim), 0.08 + 2.6 * np.clip(sim, 0, None) ** 2)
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


def _selection_order(key: str, analyzed: Sequence, ranks: dict[str, np.ndarray], limit: int) -> list[int]:
    """Детерминированный порядок треков для подборки.

    Одинаковый результат при каждом запросе: сначала по оценке, затем по id.
    Так превью на главной и открытая подборка всегда совпадают.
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
    return pool[:limit]


def _genre_name(row) -> str:
    genre = (row["genre"] or "").strip()
    if not genre:
        return ""
    main = genre.split(",")[0].split(";")[0].split("/")[0].strip()
    return main if main and len(main) <= 30 else ""


def auto_collections(rows: Sequence, size: int | None = None) -> list[dict]:
    analyzed = [r for r in rows if r["features"] and r["energy"] is not None]
    if not analyzed:
        return []
    size = size or config.COLLECTION_SIZE
    ranks = _ranks_map(analyzed)
    # В маленькой библиотеке не показываем все треки в каждой подборке.
    limit = min(size, max(1, int(len(analyzed) * 0.6)))
    result = []
    for key, title, description in COLLECTIONS:
        chosen = _selection_order(key, analyzed, ranks, limit)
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


def build_collection(rows: Sequence, key: str, size: int | None = None) -> dict | None:
    size = size or config.COLLECTION_SIZE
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
    for collection in auto_collections(rows, size):
        if collection["key"] == key:
            return collection
    return None
