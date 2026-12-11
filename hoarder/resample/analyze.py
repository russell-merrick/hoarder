"""Audio loading, key/BPM estimation, and pitched-note segmentation for Resampler.

Uses librosa (pYIN / CQT chroma) lazily when installed, and falls back to a fast
pure-NumPy/SciPy YIN + FFT-chroma analyzer so Resampler runs out of the box with
zero startup penalty on standard Python 3.12 environments.
"""

from __future__ import annotations

import io
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from hoarder.keys import (
    MAJOR_PROFILE,
    MINOR_PROFILE,
    PITCHES,
    parse_key,
    parse_key_parts,
    short_key_label,
)
from hoarder.livebpm import parse_bpm
from hoarder.stretch import browser_wav

_LIBROSA_CHECKED = False
_LIBROSA_MOD: Any = None


def _get_librosa() -> Any:
    global _LIBROSA_CHECKED, _LIBROSA_MOD
    if not _LIBROSA_CHECKED:
        _LIBROSA_CHECKED = True
        try:
            import librosa  # type: ignore

            _LIBROSA_MOD = librosa
        except Exception:
            _LIBROSA_MOD = None
    return _LIBROSA_MOD


def analyzer_backend() -> str:
    return "librosa-pyin" if _get_librosa() is not None else "numpy-yin"


@dataclass
class ResampleAnalysis:
    sample_rate: int
    channels: int
    duration_sec: float
    key_root: str
    key_mode: str
    key_confidence: float
    alt_keys: list[dict[str, Any]]
    estimated_bpm: float | None

    def key_label(self) -> str:
        return short_key_label(self.key_root, self.key_mode)


def load_audio_mono(path: Path, max_sec: float = 24.0) -> tuple[np.ndarray, int, int, float]:
    """Load audio as float32 mono (capped at max_sec) plus (sr, channels, full_duration_sec)."""
    import soundfile as sf

    try:
        info = sf.info(str(path))
        sr = int(info.samplerate)
        channels = int(info.channels)
        full_dur = float(info.frames) / max(sr, 1)
        frames = int(min(info.frames, max_sec * sr))
        data, sr = sf.read(str(path), frames=frames, dtype="float32", always_2d=True)
    except Exception:
        wav_bytes = browser_wav(path)
        with sf.SoundFile(io.BytesIO(wav_bytes)) as handle:
            sr = int(handle.samplerate)
            channels = int(handle.channels)
            full_dur = float(len(handle)) / max(sr, 1)
            frames = int(min(len(handle), max_sec * sr))
            data = handle.read(frames=frames, dtype="float32", always_2d=True)

    mono = data.mean(axis=1).astype(np.float32) if data.shape[1] > 1 else data[:, 0].astype(np.float32)
    return mono, sr, channels, round(full_dur, 3)


def _rotate(values: list[float], n: int) -> list[float]:
    n = n % len(values)
    return values[-n:] + values[:-n] if n else list(values)


def _pearson(a: np.ndarray, b: np.ndarray) -> float:
    a = a - a.mean()
    b = b - b.mean()
    denom = float(np.linalg.norm(a) * np.linalg.norm(b))
    if denom < 1e-12:
        return 0.0
    return float(np.dot(a, b) / denom)


def _fft_chroma(mono: np.ndarray, sr: int) -> np.ndarray:
    """Fold STFT magnitude spectrum into 12 pitch classes (pure NumPy)."""
    n_fft = 4096
    hop = 1024
    if mono.size < n_fft:
        padded = np.zeros(n_fft, dtype=np.float32)
        padded[: mono.size] = mono
        frames = padded[np.newaxis, :]
    else:
        n_frames = 1 + (mono.size - n_fft) // hop
        idx = np.arange(n_fft)[None, :] + (np.arange(n_frames) * hop)[:, None]
        frames = mono[idx]
    win = np.hanning(n_fft).astype(np.float32)
    spec = np.abs(np.fft.rfft(frames * win, axis=1))
    freqs = np.fft.rfftfreq(n_fft, d=1.0 / sr)
    valid = (freqs >= 65.0) & (freqs <= 2100.0)
    freqs_v = freqs[valid]
    spec_v = spec[:, valid]
    midi = 69.0 + 12.0 * np.log2(freqs_v / 440.0)
    pcs = np.round(midi).astype(int) % 12
    chroma = np.zeros(12, dtype=np.float64)
    mag_mean = spec_v.mean(axis=0)
    for pc in range(12):
        chroma[pc] = float(mag_mean[pcs == pc].sum())
    return chroma


def estimate_key(mono: np.ndarray, sr: int) -> tuple[str, str, float, list[dict[str, Any]]]:
    librosa = _get_librosa()
    if librosa is not None:
        chroma = librosa.feature.chroma_cqt(y=mono, sr=sr, hop_length=512)
        vector = chroma.mean(axis=1).astype(np.float64)
    else:
        vector = _fft_chroma(mono, sr)
    if float(vector.sum()) < 1e-9:
        return "C", "minor", 0.0, []

    scores: list[tuple[float, str, str]] = []
    for idx, root in enumerate(PITCHES):
        maj = _pearson(vector, np.array(_rotate(MAJOR_PROFILE, idx), dtype=np.float64))
        min_ = _pearson(vector, np.array(_rotate(MINOR_PROFILE, idx), dtype=np.float64))
        scores.append((maj, root, "major"))
        scores.append((min_, root, "minor"))
    scores.sort(reverse=True)
    best, root, mode = scores[0]
    second = scores[1][0] if len(scores) > 1 else 0.0
    worst = scores[-1][0]
    spread = best - worst
    conf = 0.0 if spread < 1e-9 else float(np.clip((best - second) / spread, 0.0, 1.0))
    conf = float(np.clip(0.55 * conf + 0.45 * max(best, 0.0), 0.0, 1.0))
    alt = [{"root": r, "mode": m, "score": round(s, 4)} for s, r, m in scores[1:4]]
    return root, mode, conf, alt


def estimate_bpm(mono: np.ndarray, sr: int) -> float | None:
    librosa = _get_librosa()
    if librosa is not None:
        try:
            tempo = librosa.feature.tempo(y=mono, sr=sr, aggregate=np.median)
            bpm = float(np.atleast_1d(tempo)[0])
            if np.isfinite(bpm) and 60 <= bpm <= 200:
                return round(bpm, 2)
        except Exception:
            pass
        return None
    # Lightweight envelope autocorrelation fallback (pure NumPy)
    hop = 512
    n_frames = mono.size // hop
    if n_frames < 32:
        return None
    env = np.sqrt(np.mean(mono[: n_frames * hop].reshape(n_frames, hop) ** 2, axis=1))
    diff = np.maximum(0.0, np.diff(env, prepend=env[0]))
    if float(diff.sum()) < 1e-6:
        return None
    diff = diff - diff.mean()
    ac = np.correlate(diff, diff, mode="full")[n_frames - 1 :]
    fps = sr / float(hop)
    lo = max(1, int(round(fps * 60.0 / 180.0)))
    hi = min(len(ac) - 1, int(round(fps * 60.0 / 75.0)))
    if hi <= lo:
        return None
    lag = lo + int(np.argmax(ac[lo : hi + 1]))
    if ac[lag] <= 0:
        return None
    bpm = 60.0 * fps / float(lag)
    return round(bpm, 2) if 60 <= bpm <= 200 else None


def _yin_f0_track(
    mono: np.ndarray,
    sr: int,
    *,
    hop: int = 256,
    frame_len: int = 2048,
    fmin: float = 55.0,
    fmax: float = 1400.0,
    threshold: float = 0.18,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Pure-NumPy YIN (CMNDF) pitch tracker returning (midi, voiced, times)."""
    # Downsample to <= 22050 Hz for speed while preserving full vocal/melodic band.
    work = mono
    work_sr = sr
    if sr >= 40000:
        work = mono[::2]
        work_sr = sr // 2
        hop = max(64, hop // 2)
        frame_len = max(512, frame_len // 2)

    tau_min = max(2, int(work_sr / fmax))
    tau_max = min(frame_len // 2, int(work_sr / fmin))
    if work.size < frame_len or tau_max <= tau_min:
        return np.array([]), np.array([], dtype=bool), np.array([])

    n_frames = 1 + (work.size - frame_len) // hop
    times = (np.arange(n_frames) * hop) / float(work_sr)
    midi = np.full(n_frames, np.nan, dtype=np.float64)
    voiced = np.zeros(n_frames, dtype=bool)

    peak_all = float(np.max(np.abs(work))) + 1e-12
    rms_gate = peak_all * 0.025
    fft_n = 1 << int(math.ceil(math.log2(frame_len * 2)))

    for i in range(n_frames):
        seg = work[i * hop : i * hop + frame_len]
        rms = float(np.sqrt(np.mean(seg * seg)))
        if rms < rms_gate:
            continue
        x = seg - float(seg.mean())
        # Autocorrelation via FFT for O(N log N) difference function:
        # d(tau) = sum_{j=0}^{W-1} (x[j] - x[j+tau])^2
        w = frame_len - tau_max
        if w < 32:
            continue
        a = x[:w]
        spec_a = np.fft.rfft(a, n=fft_n)
        spec_x = np.fft.rfft(x, n=fft_n)
        acf = np.fft.irfft(np.conj(spec_a) * spec_x, n=fft_n)[: tau_max + 1]
        sq = x * x
        csum = np.concatenate(([0.0], np.cumsum(sq)))
        e0 = csum[w]
        et = csum[w : w + tau_max + 1] - csum[: tau_max + 1]
        diff = np.maximum(0.0, e0 + et - 2.0 * acf)

        # Cumulative mean normalized difference function (CMNDF)
        cmndf = np.ones_like(diff)
        running = np.cumsum(diff[1:])
        denom = np.where(running > 1e-12, running, 1e-12)
        cmndf[1:] = diff[1:] * np.arange(1, tau_max + 1) / denom

        sub = cmndf[tau_min : tau_max + 1]
        below = np.where(sub < threshold)[0]
        if below.size:
            idx = int(below[0]) + tau_min
            while idx + 1 <= tau_max and cmndf[idx + 1] < cmndf[idx]:
                idx += 1
        else:
            idx = int(np.argmin(sub)) + tau_min
            if cmndf[idx] > 0.35:
                continue

        # Parabolic interpolation around local minimum
        tau = float(idx)
        if 1 <= idx < tau_max:
            s0, s1, s2 = cmndf[idx - 1], cmndf[idx], cmndf[idx + 1]
            denom_p = 2.0 * (2.0 * s1 - s2 - s0)
            if abs(denom_p) > 1e-12:
                tau += (s2 - s0) / denom_p
        if tau <= 0:
            continue
        hz = work_sr / tau
        if fmin <= hz <= fmax:
            midi[i] = 69.0 + 12.0 * math.log2(hz / 440.0)
            voiced[i] = True

    return midi, voiced, times


def detect_notes(
    mono: np.ndarray,
    sample_rate: int,
    *,
    hop: int = 256,
    change_cents: float = 70.0,
    min_dur: float = 0.07,
) -> dict[str, Any]:
    """Find held pitches and the times they change."""
    mono = np.asarray(mono, dtype=np.float32)
    if mono.ndim > 1:
        mono = mono.mean(axis=0).astype(np.float32)
    if mono.size < sample_rate // 8:
        return {"notes": [], "unique": [], "count": 0}

    max_n = int(24 * sample_rate)
    if mono.size > max_n:
        mono = mono[:max_n]

    librosa = _get_librosa()
    if librosa is not None:
        f0, voiced, _ = librosa.pyin(
            mono,
            sr=sample_rate,
            hop_length=hop,
            fmin=float(librosa.note_to_hz("C1")),
            fmax=float(librosa.note_to_hz("C7")),
        )
        midi = librosa.hz_to_midi(f0)
        times = librosa.times_like(f0, sr=sample_rate, hop_length=hop)
        voiced = np.asarray(voiced, dtype=bool)
    else:
        midi, voiced, times = _yin_f0_track(mono, sample_rate, hop=hop)

    raw: list[dict[str, Any]] = []
    start_i: int | None = None
    frames: list[float] = []

    def flush(end_i: int) -> None:
        if start_i is None or not frames:
            return
        dur = float(times[min(end_i, len(times) - 1)] - times[start_i])
        if dur < min_dur:
            return
        med = float(np.median(frames))
        pc = int(round(med)) % 12
        raw.append(
            {
                "start": round(float(times[start_i]), 3),
                "end": round(float(times[min(end_i, len(times) - 1)]), 3),
                "midi": round(med, 2),
                "name": f"{PITCHES[pc]}{int(med // 12) - 1}",
                "pc": PITCHES[pc],
            }
        )

    for i, (m, v) in enumerate(zip(midi, voiced)):
        ok = bool(v) and np.isfinite(m)
        if not ok:
            flush(i)
            start_i = None
            frames = []
            continue
        if start_i is None:
            start_i = i
            frames = [float(m)]
            continue
        center = float(np.median(frames))
        if abs(float(m) - center) * 100.0 > change_cents:
            flush(i)
            start_i = i
            frames = [float(m)]
        else:
            frames.append(float(m))
    if len(midi) > 0:
        flush(len(midi) - 1)

    notes = _drop_quiet_starts(mono, sample_rate, _merge_same_pitch(raw))
    unique: list[str] = []
    for note in notes:
        if note["pc"] not in unique:
            unique.append(note["pc"])
    for i, note in enumerate(notes):
        note["i"] = i
    return {"notes": notes, "unique": unique, "count": len(notes)}


def _merge_same_pitch(notes: list[dict[str, Any]], gap: float = 0.06) -> list[dict[str, Any]]:
    if not notes:
        return []
    out = [dict(notes[0])]
    for note in notes[1:]:
        prev = out[-1]
        same = abs(note["midi"] - prev["midi"]) < 0.6
        close = note["start"] - prev["end"] <= gap
        if same and close:
            prev["end"] = note["end"]
            prev["midi"] = round((prev["midi"] + note["midi"]) / 2, 2)
            prev["name"] = note["name"]
        else:
            out.append(dict(note))
    return out


def _drop_quiet_starts(
    mono: np.ndarray,
    sample_rate: int,
    notes: list[dict[str, Any]],
    *,
    start_ms: float = 50.0,
    floor_db: float = -28.0,
) -> list[dict[str, Any]]:
    if not notes or mono.size == 0:
        return []
    peak = float(np.max(np.abs(mono)))
    if peak < 1e-9:
        return []
    floor = peak * (10.0 ** (floor_db / 20.0))
    win = max(int(sample_rate * start_ms / 1000.0), 1)
    kept: list[dict[str, Any]] = []
    for note in notes:
        a = int(round(float(note["start"]) * sample_rate))
        b = int(round(float(note["end"]) * sample_rate))
        a = max(0, min(a, mono.size - 1))
        b = max(a + 1, min(b, mono.size))
        head = mono[a : min(a + win, b)]
        if not head.size:
            continue
        start_rms = float(np.sqrt(np.mean(np.square(head))))
        if start_rms >= floor:
            kept.append(note)
    return kept


def analyze_sample_file(
    path: Path,
    *,
    name: str | None = None,
    known_key: str = "",
    known_bpm: float | None = None,
) -> tuple[ResampleAnalysis, dict[str, Any]]:
    """Analyze one audio file for Resampler (key, BPM, and pitched-note map)."""
    mono, sr, channels, duration = load_audio_mono(path)
    label_name = name or path.name

    key_str = known_key or parse_key(label_name)
    if key_str:
        root, mode = parse_key_parts(key_str)
        conf = 1.0
        alt = [{"root": root, "mode": mode, "score": 1.0, "source": "filename"}]
    else:
        root, mode, conf, alt = estimate_key(mono, sr)

    bpm = known_bpm or parse_bpm(label_name) or estimate_bpm(mono, sr)
    notes = detect_notes(mono, sr)
    analysis = ResampleAnalysis(
        sample_rate=sr,
        channels=channels,
        duration_sec=duration,
        key_root=root,
        key_mode=mode,
        key_confidence=round(conf, 3),
        alt_keys=alt,
        estimated_bpm=bpm,
    )
    return analysis, notes
