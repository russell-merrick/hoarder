"""Thread-safe analysis LRU cache for Resampler (zero startup cost)."""

from __future__ import annotations

import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any

from hoarder.resample.analyze import ResampleAnalysis, analyze_sample_file

_LOCK = threading.Lock()
_CACHE: OrderedDict[tuple[str, int, int], tuple[ResampleAnalysis, dict[str, Any]]] = OrderedDict()
_MAX = 48


def analyze_cached(
    path: Path,
    *,
    name: str | None = None,
    known_key: str = "",
    known_bpm: float | None = None,
) -> tuple[ResampleAnalysis, dict[str, Any]]:
    resolved = path.resolve()
    stat = resolved.stat()
    key = (str(resolved), stat.st_mtime_ns, stat.st_size)
    with _LOCK:
        hit = _CACHE.get(key)
        if hit is not None:
            _CACHE.move_to_end(key)
            return hit
    result = analyze_sample_file(resolved, name=name or resolved.name, known_key=known_key, known_bpm=known_bpm)
    with _LOCK:
        _CACHE[key] = result
        _CACHE.move_to_end(key)
        while len(_CACHE) > _MAX:
            _CACHE.popitem(last=False)
    return result
