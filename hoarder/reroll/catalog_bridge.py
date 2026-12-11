"""Bridge from Hoarder's SQLite catalog (library.db) into Reroll's Asset/Catalog pool.

Eliminates Reroll's duplicate scanner and second library.db. Honors Hoarder's
folder exclusions, duplicate suppression, multi-tag roles, manual tag overrides,
genres, favorites, and Serum 1/2 preset metadata.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from hoarder.db import EXCLUDED_CLAUSE, connect, get_crate_items, row_dict, visible_ids
from hoarder.genres import GENRE_ORDER
from hoarder.genres import decode as decode_genres
from hoarder.roles import ROLE_ORDER
from hoarder.roles import decode as decode_roles
from hoarder.roots import AUDIO_EXT, SERUM_EXT
from hoarder.serum_meta import is_serum2_ext, is_serum_preset

# Map Hoarder multi-tag roles into Reroll's slot-role vocabulary.
_HOARDER_TO_REROLL_ROLE: dict[str, str] = {
    "kick": "kick",
    "clap": "clap",
    "snare": "snare",
    "hat": "hats",
    "cymbal": "hats",
    "perc": "perc",
    "shaker": "perc",
    "tom": "perc",
    "bass": "bass",
    "808": "bass",
    "lead": "lead",
    "pad": "pad",
    "pluck": "synth",
    "stab": "lead",
    "arp": "synth",
    "synth": "synth",
    "keys": "synth",
    "guitar": "synth",
    "vocals": "vocal",
    "chops": "vocal",
    "fx": "fx",
    "riser": "fx",
    "build": "fx",
    "noise": "fx",
    "loop": "loop",
}


@dataclass
class Asset:
    path: str
    name: str
    kind: str  # sample | serum
    role: str  # primary Reroll role
    ext: str
    pack: str = ""
    parent: str = ""
    category: str = ""
    origin: str = ""
    roles: tuple[str, ...] = ()
    genres: tuple[str, ...] = ()
    musical_key: str = ""
    bpm: float | None = None
    duration: float | None = None
    favorite: bool = False
    sample_id: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Catalog:
    samples: list[Asset] = field(default_factory=list)
    serum: list[Asset] = field(default_factory=list)
    sample_roots: list[str] = field(default_factory=list)
    serum_roots: list[str] = field(default_factory=list)
    scanned: bool = True
    last_error: str | None = None

    def by_role(self, role: str, kind: str | None = None) -> list[Asset]:
        role = role.lower()
        if kind == "serum":
            pool = self.serum
        elif kind == "sample":
            pool = self.samples
        else:
            pool = self.samples + self.serum
        return [a for a in pool if a.role == role or role in a.roles]

    def role_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for a in self.samples + self.serum:
            counts[a.role] = counts.get(a.role, 0) + 1
        return dict(sorted(counts.items(), key=lambda x: (-x[1], x[0])))

    def serum_categories(self) -> list[str]:
        cats = {a.category for a in self.serum if a.category}
        return sorted(cats)

    def summary(self) -> dict[str, Any]:
        packs = {a.pack for a in self.samples if a.pack}
        serum1 = sum(1 for a in self.serum if a.ext.lower() == ".fxp")
        serum2 = sum(1 for a in self.serum if is_serum2_ext(a.ext))
        serum_factory = sum(1 for a in self.serum if (a.origin or "").lower() == "factory")
        serum_splice = sum(1 for a in self.serum if (a.origin or "").lower() == "splice")
        serum_user = sum(1 for a in self.serum if (a.origin or "").lower() == "user")
        return {
            "scanned": self.scanned,
            "sample_count": len(self.samples),
            "serum_count": len(self.serum),
            "serum1_count": serum1,
            "serum2_count": serum2,
            "serum_factory_count": serum_factory,
            "serum_splice_count": serum_splice,
            "serum_user_count": serum_user,
            "pack_count": len(packs),
            "sample_roots": self.sample_roots,
            "serum_roots": self.serum_roots,
            "role_counts": self.role_counts(),
            "serum_categories": self.serum_categories(),
            "last_error": self.last_error,
        }


def is_factory_serum(asset: Asset) -> bool:
    if asset.kind != "serum":
        return False
    origin = (asset.origin or "").lower()
    if origin in ("factory", "splice", "user"):
        return origin == "factory"
    return (asset.ext or "").lower() == ".fxp"


def _row_to_asset(data: dict[str, Any]) -> Asset | None:
    ext = str(data.get("ext") or "").lower()
    is_serum = is_serum_preset(ext, str(data.get("path") or ""))
    if not is_serum and ext not in AUDIO_EXT:
        return None
    hoarder_roles = visible_ids(
        data.get("roles") or "",
        data.get("role_add") or "",
        data.get("role_remove") or "",
        decode_roles,
        ROLE_ORDER,
    )
    hoarder_genres = visible_ids(
        data.get("genres") or "",
        data.get("genre_add") or "",
        data.get("genre_remove") or "",
        decode_genres,
        GENRE_ORDER,
    )
    mapped_roles: list[str] = []
    for r in hoarder_roles:
        m = _HOARDER_TO_REROLL_ROLE.get(r, r)
        if m not in mapped_roles:
            mapped_roles.append(m)
        if r not in mapped_roles:
            mapped_roles.append(r)

    category = (data.get("preset_category") or "").lower()
    origin = (data.get("preset_origin") or "").lower()
    if is_serum and category and category not in mapped_roles:
        mapped_roles.insert(0, category)

    primary_role = mapped_roles[0] if mapped_roles else (category if is_serum and category else "unknown")
    path_str = str(data.get("path") or "")
    return Asset(
        path=path_str,
        name=str(data.get("name") or Path(path_str).name),
        kind="serum" if is_serum else "sample",
        role=primary_role,
        ext=ext,
        pack=str(data.get("pack") or ""),
        parent=str(data.get("folder") or Path(path_str).parent),
        category=category,
        origin=origin,
        roles=tuple(mapped_roles),
        genres=tuple(hoarder_genres),
        musical_key=str(data.get("musical_key") or ""),
        bpm=data.get("bpm"),
        duration=data.get("duration"),
        favorite=bool(data.get("favorite")),
        sample_id=int(data["id"]) if data.get("id") is not None else None,
    )


def load_catalog_from_hoarder(
    db_path: Path,
    roots: tuple[Any, ...] | list[Any] = (),
    *,
    favorites_only: bool = False,
    crate_id: int | None = None,
) -> Catalog:
    """Build a Reroll Catalog directly from Hoarder's SQLite library."""
    cat = Catalog(scanned=True)
    for r in roots:
        rid = getattr(r, "id", "")
        rpath = str(getattr(r, "path", ""))
        if "serum" in rid.lower():
            cat.serum_roots.append(rpath)
        else:
            cat.sample_roots.append(rpath)

    conn = connect(db_path)
    try:
        if crate_id is not None:
            rows = get_crate_items(conn, crate_id)
        else:
            allowed_ext = tuple(AUDIO_EXT | SERUM_EXT | {".vstpreset"})
            marks = ",".join("?" for _ in allowed_ext)
            clauses = [f"ext IN ({marks})", "dupe = 0", EXCLUDED_CLAUSE]
            params: list[Any] = list(allowed_ext)
            if favorites_only:
                clauses.append("favorite = 1")
            sql = (
                "SELECT id, path, name, ext, root, pack, folder, duration, "
                "roles, genres, role_add, role_remove, genre_add, genre_remove, "
                "musical_key, bpm, favorite, preset_category, preset_origin "
                f"FROM samples WHERE {' AND '.join(clauses)}"
            )
            rows = conn.execute(sql, params).fetchall()
    finally:
        conn.close()

    for row in rows:
        asset = _row_to_asset(row_dict(row))
        if asset is None:
            continue
        if asset.kind == "serum":
            cat.serum.append(asset)
        else:
            cat.samples.append(asset)
    return cat
