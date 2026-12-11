"""Sample roots Hoarder is allowed to read.

Projects are not a root. Hoarder indexes these folders in place and never
moves, renames, or deletes the audio files. The list lives in roots.json,
which is not in the repo; roots.example.json shows the format.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path

from hoarder.serum_meta import DEFAULT_SERUM_DIRS, SERUM_EXT

ROOTS_FILE = Path(__file__).resolve().parent.parent / "roots.json"


@dataclass(frozen=True)
class Root:
    id: str
    label: str
    path: Path


def load_roots(path: Path = ROOTS_FILE) -> tuple[Root, ...]:
    """Library folders from roots.json. No file means no folders."""
    if not path.is_file():
        return ()
    entries = json.loads(path.read_text(encoding="utf-8"))
    return tuple(
        Root(str(entry["id"]), str(entry["label"]), Path(entry["path"]).expanduser())
        for entry in entries
    )


def default_bounces_dir(db_path: Path | None = None) -> Path:
    """Managed folder for Resampler / Reroll bounces so they index cleanly into the library."""
    base = Path(db_path).resolve().parent if db_path is not None else ROOTS_FILE.parent
    return base / "bounces"


def load_studio_roots(path: Path = ROOTS_FILE, db_path: Path | None = None) -> tuple[Root, ...]:
    """roots.json plus any present default Xfer Serum folders and the managed bounces folder."""
    base = list(load_roots(path))
    resolved: list[Path] = []
    seen_ids = {r.id for r in base}
    for r in base:
        try:
            resolved.append(r.path.resolve())
        except OSError:
            pass

    def _covered(candidate: Path) -> bool:
        try:
            c = candidate.resolve()
        except OSError:
            return False
        return any(c == existing or existing in c.parents for existing in resolved)

    serum_candidates = (
        ("serum1_xfer", "Serum 1 (Xfer)", DEFAULT_SERUM_DIRS[0]),
        ("serum2_xfer", "Serum 2 (Xfer)", DEFAULT_SERUM_DIRS[1]),
    )
    for rid, label, folder in serum_candidates:
        if rid in seen_ids or not folder.is_dir() or _covered(folder):
            continue
        base.append(Root(rid, label, folder))
        seen_ids.add(rid)
        try:
            resolved.append(folder.resolve())
        except OSError:
            pass

    bounces = default_bounces_dir(db_path)
    if "bounces" not in seen_ids and not _covered(bounces):
        bounces.mkdir(parents=True, exist_ok=True)
        base.append(Root("bounces", "Bounces", bounces))
    return tuple(base)

AUDIO_EXT = frozenset({
    ".wav",
    ".aif",
    ".aiff",
    ".flac",
    ".mp3",
    ".ogg",
    ".opus",
    ".caf",
    ".rex",
    ".rx2",
})

PRESET_EXT = frozenset({
    ".vstpreset",
    ".adv",
}) | SERUM_EXT

INDEXED_EXT = AUDIO_EXT | PRESET_EXT


def default_preview_dir() -> Path:
    """Shared preview WAV cache directory (matches enABLEr's ``ABL_PREVIEW_DIR``)."""
    override = os.environ.get("ABL_PREVIEW_DIR")
    if override:
        return Path(override)
    return Path.home() / ".abl" / "previews"


def preview_path_for(preset_path: str | Path, cache_dir: Path | None = None) -> Path:
    """Deterministic preview WAV path for a ``.vstpreset`` or ``.adv`` file."""
    src = Path(preset_path)
    key = src.stem.strip().lower().encode("utf-8")
    digest = hashlib.sha1(key).hexdigest()[:8]
    safe = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in src.stem)[:60]
    folder = cache_dir or default_preview_dir()
    return folder / f"{safe}_{digest}.wav"


def is_under_root(path: Path, roots: tuple[Root, ...] | list[Root]) -> bool:
    """True when path resolves to a file inside one of the library roots."""
    try:
        resolved = path.resolve()
    except OSError:
        return False
    for root in roots:
        try:
            base = root.path.resolve()
        except OSError:
            continue
        if resolved == base or base in resolved.parents:
            return True
    return False
