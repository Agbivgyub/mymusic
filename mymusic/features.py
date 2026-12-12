"""Аудиоанализ: темп, энергия, «валентность», тональность, тембр.

Никаких тяжёлых зависимостей: только numpy + ffmpeg для декодирования.
Считаем признаки на 90-секундном фрагменте из середины трека.
"""
from __future__ import annotations

import math
import subprocess

import numpy as np

from . import config

N_FFT = 2048
HOP = 512
N_MELS = 40
N_MFCC = 13

# Профили Крумхансл—Кесслера для определения тональности.
_MAJOR = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88])
_MINOR = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17])

_NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]


def _hz2mel(f: np.ndarray | float) -> np.ndarray | float:
    return 2595.0 * np.log10(1.0 + np.asarray(f) / 700.0)


def _mel2hz(m: np.ndarray | float) -> np.ndarray | float:
    return 700.0 * (10.0 ** (np.asarray(m) / 2595.0) - 1.0)


def _mel_filterbank(sr: int, n_fft: int, n_mels: int = N_MELS) -> np.ndarray:
    fmin, fmax = 20.0, sr / 2.0
    mels = np.linspace(_hz2mel(fmin), _hz2mel(fmax), n_mels + 2)
    freqs = _mel2hz(mels)
    bins = np.floor((n_fft + 1) * freqs / sr).astype(int)
    fb = np.zeros((n_mels, n_fft // 2 + 1), dtype=np.float32)
    for i in range(n_mels):
        left, center, right = bins[i], bins[i + 1], bins[i + 2]
        center = max(center, left + 1)
        right = max(right, center + 1)
        for j in range(left, min(center, fb.shape[1])):
            fb[i, j] = (j - left) / (center - left)
        for j in range(center, min(right, fb.shape[1])):
            fb[i, j] = (right - j) / (right - center)
    return fb


def _dct_matrix(n_in: int, n_out: int) -> np.ndarray:
    k = np.arange(n_out)[:, None]
    n = np.arange(n_in)[None, :]
    return (np.cos(np.pi * k * (2 * n + 1) / (2 * n_in)) * math.sqrt(2.0 / n_in)).astype(np.float32)


def decode(path: str, duration: float) -> np.ndarray:
    """Декодирует моно-фрагмент из середины трека в float32."""
    seconds = config.ANALYSIS_SECONDS
    start = max(0.0, (duration - seconds) / 2.0) if duration > seconds else 0.0
    cmd = [
        "ffmpeg", "-nostdin", "-v", "error",
        "-ss", f"{start:.3f}", "-t", f"{seconds:.3f}",
        "-i", path, "-map", "0:a:0",
        "-ac", "1", "-ar", str(config.ANALYSIS_SR),
        "-f", "f32le", "-",
    ]
    proc = subprocess.run(cmd, capture_output=True)
    if proc.returncode != 0 or not proc.stdout:
        raise RuntimeError(proc.stderr.decode("utf-8", "replace")[:500] or "ffmpeg failed")
    return np.frombuffer(proc.stdout, dtype=np.float32).copy()


def _pearson(a: np.ndarray, b: np.ndarray) -> float:
    a = a - a.mean()
    b = b - b.mean()
    denom = float(np.linalg.norm(a) * np.linalg.norm(b))
    return float(a @ b / denom) if denom else 0.0


def _estimate_key(spec: np.ndarray, freqs: np.ndarray) -> tuple[int, int, float]:
    mask = (freqs >= 55.0) & (freqs <= 2500.0)
    if not mask.any():
        return 0, 0, 0.0
    pcs = np.mod(np.round(12.0 * np.log2(freqs[mask] / 440.0)).astype(int), 12)
    energy = spec[:, mask].mean(axis=0)
    chroma = np.zeros(12, dtype=np.float64)
    np.add.at(chroma, pcs, energy)
    if chroma.sum() <= 0:
        return 0, 0, 0.0
    chroma /= chroma.sum()

    scores: list[tuple[float, int, int]] = []
    for tonic in range(12):
        for mode, profile in ((0, _MAJOR), (1, _MINOR)):
            rotated = np.roll(profile, -tonic)
            scores.append((_pearson(chroma, rotated), tonic, mode))
    scores.sort(reverse=True)
    best, tonic, mode = scores[0]
    confidence = max(0.0, min(1.0, (best - scores[1][0]) * 3.0))
    return tonic, mode, confidence


def _estimate_tempo(onset: np.ndarray, fps: float) -> tuple[float, float]:
    if len(onset) < 8 or not np.any(onset):
        return 0.0, 0.0
    env = onset - onset.mean()
    ac = np.correlate(env, env, mode="full")[len(env) - 1:]
    if ac[0] <= 0:
        return 0.0, 0.0
    ac = ac / ac[0]

    bpms = np.arange(58.0, 200.0, 0.5)
    best_score, best_bpm = -1.0, 0.0
    for bpm in bpms:
        lag = 60.0 * fps / bpm
        score = 0.0
        for mult in (1, 2, 3, 4):
            pos = lag * mult
            if pos >= len(ac) - 1:
                break
            i = int(round(pos))
            score += max(ac[max(0, i - 1):i + 2]) / mult
        # Лёгкий приоритет для типичных танцевальных темпов.
        prior = math.exp(-0.5 * (math.log2(bpm / 120.0) / 0.45) ** 2)
        score *= 0.55 + 0.45 * prior
        if score > best_score:
            best_score, best_bpm = score, float(bpm)

    beat_strength = float(np.clip(best_score / 1.6, 0.0, 1.0))
    return best_bpm, beat_strength


def key_name(key_index: int | None, key_mode: int | None) -> str:
    if key_index is None:
        return ""
    name = _NOTE_NAMES[int(key_index) % 12]
    return f"{name}m" if key_mode == 1 else name


def analyze(samples: np.ndarray, sr: int = config.ANALYSIS_SR) -> dict:
    if samples.size < N_FFT:
        samples = np.pad(samples, (0, N_FFT - samples.size))

    frames = np.lib.stride_tricks.sliding_window_view(samples, N_FFT)[::HOP]
    frames = frames * np.hanning(N_FFT).astype(np.float32)
    spec = np.abs(np.fft.rfft(frames, axis=1)).astype(np.float32)
    freqs = np.fft.rfftfreq(N_FFT, 1.0 / sr)
    fps = sr / HOP

    # Громкость и энергия (без тишины).
    rms = np.sqrt(np.mean(frames.astype(np.float64) ** 2, axis=1))
    rms = rms[rms > 1e-6]
    loud_db = 20.0 * math.log10(float(rms.mean()) + 1e-9) if rms.size else -60.0
    loud_p80 = float(np.percentile(rms, 80)) if rms.size else 0.0
    loud_p80_db = 20.0 * math.log10(loud_p80 + 1e-9)
    energy = float(np.clip((loud_p80_db + 42.0) / 38.0, 0.0, 1.0))

    # Спектральный центроид → «яркость».
    mag_sum = spec.sum(axis=1) + 1e-9
    centroid = (spec * freqs).sum(axis=1) / mag_sum
    brightness_hz = float(np.mean(centroid))
    brightness = float(np.clip(brightness_hz / 4000.0, 0.0, 1.0))

    # Мел-спектрограмма и MFCC.
    fb = _mel_filterbank(sr, N_FFT)
    mel = spec @ fb.T
    logmel = np.log(mel + 1e-9)
    mfcc = logmel @ _dct_matrix(N_MELS, N_MFCC).T
    mfcc_mean = mfcc.mean(axis=0)
    mfcc_std = mfcc.std(axis=0)

    # Спектральный поток (onset-огибающая).
    flux_frames = np.maximum(np.diff(logmel, axis=0), 0.0).mean(axis=1)
    flux = float(np.clip(flux_frames.mean() / 1.2, 0.0, 1.0))
    onset = flux_frames - np.convolve(flux_frames, np.ones(9) / 9, mode="same")
    onset = np.maximum(onset, 0.0)

    bpm, beat_strength = _estimate_tempo(onset, fps)
    key_index, key_mode, key_conf = _estimate_key(spec, freqs)

    # Танцевальность: ровный бит + умеренный темп + энергия.
    tempo_fit = math.exp(-0.5 * (math.log2(max(bpm, 1.0) / 118.0) / 0.42) ** 2)
    danceability = float(np.clip(beat_strength * tempo_fit * (0.45 + 0.55 * energy) * 1.35, 0.0, 1.0))

    # «Валентность»: мажор + яркость + умеренно быстрый темп.
    mode_score = (1.0 if key_mode == 0 else -1.0) * (0.3 + 0.7 * key_conf)
    valence = 0.5 + 0.28 * (brightness - 0.35) + 0.14 * mode_score + 0.10 * (min(bpm, 160.0) / 160.0 - 0.5)
    valence = float(np.clip(valence, 0.0, 1.0))

    chroma = np.zeros(12, dtype=np.float32)
    mask = (freqs >= 55.0) & (freqs <= 2500.0)
    if mask.any():
        pcs = np.mod(np.round(12.0 * np.log2(freqs[mask] / 440.0)).astype(int), 12)
        np.add.at(chroma, pcs, spec[:, mask].mean(axis=0).astype(np.float32))
        if chroma.sum() > 0:
            chroma /= chroma.sum()

    vector = np.concatenate([
        np.array([min(bpm, 200.0) / 200.0, energy, danceability, valence,
                  brightness, flux, float(np.clip((loud_db + 45.0) / 40.0, 0.0, 1.0))],
                 dtype=np.float32),
        chroma,
        mfcc_mean.astype(np.float32),
        mfcc_std.astype(np.float32),
    ]).astype(np.float32)

    return {
        "bpm": round(bpm, 1),
        "energy": round(energy, 3),
        "danceability": round(danceability, 3),
        "valence": round(valence, 3),
        "brightness": round(brightness, 3),
        "flux": round(flux, 3),
        "loudness": round(loud_db, 1),
        "key_index": int(key_index),
        "key_mode": int(key_mode),
        "features": vector.tobytes(),
    }


def analyze_file(path: str, duration: float) -> dict:
    samples = decode(path, duration)
    if samples.size == 0:
        raise RuntimeError("пустой аудиопоток")
    return analyze(samples)
