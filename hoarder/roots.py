"""Sample roots Hoarder is allowed to read.

Projects are not a root. Hoarder indexes these folders in place and never
moves, renames, or deletes the audio files. The list lives in roots.json,
which is not in the repo; roots.example.json shows the format.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

from hoarder.paths import data_root, default_roots_file
from hoarder.serum_meta import DEFAULT_SERUM_DIRS, SERUM_EXT

ROOTS_FILE = default_roots_file()


@dataclass(frozen=True)
class Root:
    id: str
    label: str
    path: Path


def _roots_file(path: Path | None = None) -> Path:
    return path if path is not None else default_roots_file()


def load_roots(path: Path | None = None) -> tuple[Root, ...]:
    """Library folders from roots.json. No file means no folders."""
    target = _roots_file(path)
    if not target.is_file():
        return ()
    entries = json.loads(target.read_text(encoding="utf-8"))
    return tuple(
        Root(str(entry["id"]), str(entry["label"]), Path(entry["path"]).expanduser())
        for entry in entries
    )


def save_roots(entries: list[dict[str, str]], path: Path | None = None) -> Path:
    """Persist user-configured sample roots to roots.json."""
    target = _roots_file(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(entries, indent=2) + "\n", encoding="utf-8")
    return target


def _slugify_root_id(label: str, existing: set[str]) -> str:
    base = re.sub(r"[^a-z0-9]+", "_", (label or "folder").lower()).strip("_") or "folder"
    candidate = base
    n = 2
    while candidate in existing or candidate in {"bounces", "serum1_xfer", "serum2_xfer"}:
        candidate = f"{base}_{n}"
        n += 1
    return candidate


def add_root_folder(folder_path: str | Path, label: str | None = None, path: Path | None = None) -> Root:
    """Add a folder to roots.json (deduplicating by resolved path) and return the Root."""
    folder = Path(folder_path).expanduser().resolve()
    if not folder.is_dir():
        raise ValueError(f"Folder does not exist: {folder}")
    target = _roots_file(path)
    existing = list(load_roots(target))
    for r in existing:
        try:
            if r.path.resolve() == folder:
                return r
        except OSError:
            continue
    clean_label = (label or folder.name or str(folder)).strip()
    rid = _slugify_root_id(clean_label, {r.id for r in existing})
    added = Root(rid, clean_label, folder)
    entries = [{"id": r.id, "label": r.label, "path": str(r.path)} for r in existing]
    entries.append({"id": added.id, "label": added.label, "path": str(added.path)})
    save_roots(entries, target)
    return added


def remove_root_folder(root_id: str, path: Path | None = None) -> bool:
    """Remove a user-configured root by id from roots.json. Returns True if removed."""
    target = _roots_file(path)
    existing = list(load_roots(target))
    kept = [r for r in existing if r.id != root_id]
    if len(kept) == len(existing):
        return False
    entries = [{"id": r.id, "label": r.label, "path": str(r.path)} for r in kept]
    save_roots(entries, target)
    return True


def default_bounces_dir(db_path: Path | None = None) -> Path:
    """Managed folder for Resampler / Reroll bounces so they index cleanly into the library."""
    base = Path(db_path).resolve().parent if db_path is not None else data_root()
    return base / "bounces"


def load_studio_roots(path: Path | None = None, db_path: Path | None = None) -> tuple[Root, ...]:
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

    serum_candidates: list[tuple[str, str, Path]] = []
    for idx, folder in enumerate(DEFAULT_SERUM_DIRS):
        is_s2 = "serum 2" in str(folder).lower()
        rid = f"serum2_xfer{'_user' if idx >= 2 else ''}" if is_s2 else f"serum1_xfer{'_user' if idx >= 2 else ''}"
        label = "Serum 2 (Xfer)" if is_s2 else "Serum 1 (Xfer)"
        serum_candidates.append((rid, label, folder))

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
