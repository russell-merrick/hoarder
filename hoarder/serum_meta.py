"""Serum 1 (.fxp) and Serum 2 (.SerumPreset) category and origin classification."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from hoarder.roles import ROLE_SET, decode as decode_roles, encode as encode_roles

SERUM_EXT = frozenset({".fxp", ".serumpreset"})


def _default_serum_dirs() -> tuple[Path, ...]:
    if sys.platform == "darwin":
        return (
            Path("/Library/Audio/Presets/Xfer Records/Serum Presets/Presets"),
            Path("/Library/Audio/Presets/Xfer Records/Serum 2 Presets/Presets"),
            Path.home() / "Library/Audio/Presets/Xfer Records/Serum Presets/Presets",
            Path.home() / "Library/Audio/Presets/Xfer Records/Serum 2 Presets/Presets",
        )
    return (
        Path(os.path.expandvars(r"%USERPROFILE%\Documents\Xfer\Serum Presets\Presets")),
        Path(os.path.expandvars(r"%USERPROFILE%\Documents\Xfer\Serum 2 Presets\Presets")),
    )


DEFAULT_SERUM_DIRS: tuple[Path, ...] = _default_serum_dirs()

SERUM_FOLDER_ROLE: dict[str, str] = {
    "bass": "bass",
    "bass (hard)": "bass",
    "leads": "lead",
    "lead": "lead",
    "pads": "pad",
    "pad": "pad",
    "plucked": "pluck",
    "pluck": "pluck",
    "seq": "seq",
    "synth": "synth",
    "fx": "fx",
    "sfx": "fx",
    "misc": "synth",
    "splice": "synth",
    "user": "synth",
    "arp": "arp",
    "bell": "bell",
    "brass": "brass",
    "chord": "chord",
    "drum": "perc",
    "drumkit": "perc",
    "e piano": "keys",
    "guitar": "guitar",
    "hit": "fx",
    "hoover": "hoover",
    "instrument": "synth",
    "keyboard": "keys",
    "loop": "loop",
    "mallet": "mallet",
    "orchestral": "pad",
    "organ": "organ",
    "piano": "piano",
    "soundscape": "pad",
    "string": "pad",
    "strings": "pad",
    "keys": "keys",
    "template": "synth",
    "vox": "vocal",
    "vocal": "vocal",
    "vocals": "vocal",
    "woodwind": "synth",
}

SERUM_TYPE_OPTIONS: tuple[str, ...] = (
    "any",
    "bass",
    "lead",
    "arp",
    "pad",
    "pluck",
    "seq",
    "synth",
    "keys",
    "piano",
    "organ",
    "hoover",
    "bell",
    "chord",
    "guitar",
    "mallet",
    "loop",
    "fx",
    "vocal",
)

SERUM1_FACTORY_PACKS = frozenset(
    {
        "bass",
        "bass (hard)",
        "fx",
        "leads",
        "misc",
        "pads",
        "plucked",
        "seq",
        "synth",
        "templates",
        "template",
    }
)

_CATEGORY_TO_HOARDER_ROLE: dict[str, str] = {
    "bass": "bass",
    "lead": "lead",
    "pad": "pad",
    "pluck": "pluck",
    "arp": "arp",
    "synth": "synth",
    "seq": "synth",
    "keys": "keys",
    "piano": "keys",
    "organ": "keys",
    "guitar": "guitar",
    "fx": "fx",
    "perc": "perc",
    "loop": "loop",
    "vocal": "vocals",
    "chord": "synth",
    "bell": "synth",
    "brass": "synth",
    "hoover": "lead",
    "mallet": "pluck",
}


SERUM2_EXT = frozenset({".serumpreset", ".vstpreset"})
_SERUM2_VST3_CID = b"56534558667350736572756D2032"


def is_serum_ext(ext: str) -> bool:
    return (ext or "").lower() in SERUM_EXT


def is_serum_preset(ext: str, path: str = "") -> bool:
    """Return True for Serum 1 (.fxp), Serum 2 (.SerumPreset), or Serum 2 (.vstpreset)."""
    low = (ext or "").lower()
    if low in SERUM_EXT:
        return True
    if low == ".vstpreset":
        if "serum" in (path or "").lower():
            return True
        if path:
            try:
                p = Path(path)
                if p.is_file():
                    head = p.read_bytes()[:48]
                    if head.startswith(b"VST3") and _SERUM2_VST3_CID in head:
                        return True
            except OSError:
                pass
    return False


def is_serum2_ext(ext: str) -> bool:
    return (ext or "").lower() in SERUM2_EXT


def _folder_key(folder: str, path: str = "") -> str | None:
    parts = [p.lower() for p in (folder or "").replace("\\", "/").split("/") if p]
    if not parts and path:
        norm = path.replace("\\", "/")
        parts = [p.lower() for p in norm.split("/")[:-1] if p]
    for part in reversed(parts):
        if part in SERUM_FOLDER_ROLE:
            return part
    if parts and parts[0] in SERUM_FOLDER_ROLE:
        return parts[0]
    return None


def classify_serum_category(name: str, folder: str, path: str = "", roles_encoded: str = "") -> str:
    """Stable Serum browser category id (bass, lead, arp, pad, ...)."""
    key = _folder_key(folder, path)
    if not key:
        roles = decode_roles(roles_encoded)
        if roles:
            first = roles[0]
            return "vocal" if first == "vocals" else first
        return "synth"
    role = SERUM_FOLDER_ROLE.get(key, key)
    if key in ("bass", "bass (hard)"):
        return "bass"
    if key in ("lead", "leads"):
        return "lead"
    if key in ("pad", "pads", "orchestral", "soundscape", "string", "strings"):
        return "pad"
    if key in ("sfx", "fx", "hit"):
        return "fx"
    if key in ("e piano", "keyboard", "keys"):
        return "keys"
    if key in ("drum", "drumkit"):
        return "perc"
    if key in ("vox", "vocal", "vocals"):
        return "vocal"
    return role if role in SERUM_TYPE_OPTIONS else key.replace(" ", "-")


def classify_serum_origin(ext: str, pack: str, folder: str, path: str = "") -> str:
    """Classify preset bank source: factory | splice | user."""
    pack_low = (pack or "").lower()
    blob = f"/{folder}/{path}".lower().replace("\\", "/")
    if pack_low == "splice" or "/splice/" in blob:
        return "splice"
    if pack_low == "user" or "/user/" in blob:
        return "user"
    if pack_low == "factory" or "/factory/" in blob:
        return "factory"
    if pack_low in ("s1 presets", "s1 preset") or "/s1 presets/" in blob:
        return "factory"

    under_xfer = "xfer" in blob or any(
        str(d).lower().replace("\\", "/") in blob for d in DEFAULT_SERUM_DIRS
    )
    if under_xfer and (ext or "").lower() == ".fxp":
        if pack_low in SERUM1_FACTORY_PACKS:
            return "factory"
        if pack_low and pack_low not in ("splice", "user"):
            return "factory"
    return "user"


def enrich_serum_roles(roles_encoded: str, category: str) -> str:
    """Ensure Serum presets carry the Hoarder role matching their folder category."""
    mapped = _CATEGORY_TO_HOARDER_ROLE.get((category or "").lower())
    if not mapped or mapped not in ROLE_SET:
        return roles_encoded
    roles = decode_roles(roles_encoded)
    if mapped not in roles:
        roles.append(mapped)
    return encode_roles(roles)
