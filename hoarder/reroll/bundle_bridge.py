"""Unifies Hoarder Bundles (crates) and Reroll sessions into one collection concept.

A Bundle in Browse can be opened directly in Reroll (every sample/preset becomes
a locked track, merged with any saved Reroll chords/MIDI/session state), and a
Reroll session can be saved back into a Bundle so Browse's sidebar reflects all
its tracks.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from hoarder.db import (
    create_crate,
    get_crate,
    get_crate_items,
    row_dict,
    set_crate_session,
    visible_ids,
)
from hoarder.genres import GENRE_ORDER
from hoarder.genres import decode as decode_genres
from hoarder.roles import ROLE_ORDER
from hoarder.roles import decode as decode_roles
from hoarder.roots import AUDIO_EXT
from hoarder.serum_meta import is_serum2_ext, is_serum_preset

_SERUM_TRACK_TYPES = {
    "bass": "bass",
    "lead": "lead",
    "pad": "pads",
    "arp": "arp",
    "pluck": "lead",
    "keys": "keys",
    "piano": "keys",
    "organ": "keys",
    "guitar": "guitar",
    "brass": "brass",
    "chord": "chorus",
    "vocal": "chorus",
}


def infer_track_type(item: dict[str, Any]) -> tuple[str, str]:
    """Infer (track_type, kind) for a Hoarder catalog item."""
    ext = str(item.get("ext") or "").lower()
    roles = item.get("roles")
    if isinstance(roles, str):
        roles = visible_ids(
            roles,
            item.get("role_add") or "",
            item.get("role_remove") or "",
            decode_roles,
            ROLE_ORDER,
        )
    rset = set(roles or [])
    if is_serum_preset(ext, str(item.get("path") or "")):
        cat = str(item.get("preset_category") or "").lower()
        if cat in _SERUM_TRACK_TYPES:
            return _SERUM_TRACK_TYPES[cat], "serum"
        if "bass" in rset:
            return "bass", "serum"
        if "pad" in rset:
            return "pads", "serum"
        if "keys" in rset:
            return "keys", "serum"
        if "guitar" in rset:
            return "guitar", "serum"
        return "lead", "serum"

    if "kick" in rset:
        return "kick", "sample"
    if "clap" in rset:
        return "clap", "sample"
    if "snare" in rset:
        return "clap", "sample"
    if "hat" in rset or "cymbal" in rset:
        return "hats", "sample"
    if "perc" in rset or "shaker" in rset or "tom" in rset:
        return "perc", "sample"
    if "vocals" in rset or "chops" in rset:
        return "vocal", "sample"
    if "bass" in rset or "808" in rset:
        return "bass_audio", "sample"
    if rset & {"lead", "synth", "pad", "pluck", "arp", "keys", "stab", "guitar"}:
        return "lead_audio", "sample"
    if rset & {"fx", "riser", "build", "noise"}:
        return "fx", "sample"
    if "loop" in rset:
        return "lead_audio", "sample"
    return "lead_audio", "sample"


def _unique_track_id(ttype: str, existing: set[str]) -> str:
    if ttype not in existing:
        existing.add(ttype)
        return ttype
    idx = 2
    while f"{ttype}__{idx}" in existing:
        idx += 1
    tid = f"{ttype}__{idx}"
    existing.add(tid)
    return tid


def sample_to_reroll_slot(item: dict[str, Any], existing_ids: set[str]) -> tuple[str, dict[str, Any]]:
    """Build a locked Reroll slot dict from a Hoarder sample/preset row."""
    ttype, kind = infer_track_type(item)
    tid = _unique_track_id(ttype, existing_ids)
    ext = str(item.get("ext") or "").lower()
    pack = str(item.get("pack") or "")
    name = str(item.get("name") or Path(str(item.get("path") or "")).name)
    if kind == "serum":
        eng = "Serum 2" if is_serum2_ext(ext) else "Serum 1"
        display = f"{eng} · {pack} / {name}" if pack else f"{eng} · {name}"
        meta = f"{eng} · {pack} · preset" if pack else f"{eng} · preset"
    else:
        display = name
        meta = f"{pack} · sample" if pack else "sample"
    slot = {
        "id": tid,
        "role": ttype,
        "type": ttype,
        "locked": True,
        "empty": False,
        "path": str(item.get("path") or ""),
        "name": display,
        "kind": kind,
        "pack": pack,
        "meta": meta,
        "ext": ext,
        "sample_id": item.get("id"),
        "serum_engine": "s2" if is_serum2_ext(ext) else ("s1" if ext == ".fxp" else "both"),
        "serum_type": str(item.get("preset_category") or ttype) if kind == "serum" else "any",
    }
    return tid, slot


def bundle_to_reroll_session(
    conn: sqlite3.Connection,
    crate_id: int,
    *,
    default_bpm: int = 140,
    default_key: str = "F minor",
    default_style: str = "Techno",
) -> dict[str, Any] | None:
    """Convert a Hoarder Bundle into a playable Reroll session.

    If the Bundle already stores a saved Reroll session (`session_json`), restore
    it and merge in any new items added to the Bundle from Browse.
    """
    crate = get_crate(conn, crate_id)
    if crate is None:
        return None

    rows = [row_dict(r) for r in get_crate_items(conn, crate_id)]
    # Normalize roles/genres for each row
    items: list[dict[str, Any]] = []
    for r in rows:
        ext = str(r.get("ext") or "").lower()
        if ext not in AUDIO_EXT and not is_serum_preset(ext, str(r.get("path") or "")):
            continue
        r["roles"] = visible_ids(
            r.get("roles") or "",
            r.get("role_add") or "",
            r.get("role_remove") or "",
            decode_roles,
            ROLE_ORDER,
        )
        r["genres"] = visible_ids(
            r.get("genres") or "",
            r.get("genre_add") or "",
            r.get("genre_remove") or "",
            decode_genres,
            GENRE_ORDER,
        )
        items.append(r)

    saved = crate.get("session")
    if isinstance(saved, dict) and saved.get("track_order"):
        doc = dict(saved)
        track_order = list(doc.get("track_order") or [])
        slots = dict(doc.get("slots") or {})
        existing_ids = set(track_order)
        existing_paths = {
            str(s.get("path") or "").lower()
            for s in slots.values()
            if isinstance(s, dict) and s.get("path")
        }
        # Merge any newly added Bundle items from Browse as locked tracks.
        for item in items:
            p = str(item.get("path") or "")
            if p and p.lower() not in existing_paths:
                tid, slot = sample_to_reroll_slot(item, existing_ids)
                track_order.append(tid)
                slots[tid] = slot
                existing_paths.add(p.lower())
        doc["crate_id"] = crate["id"]
        doc["name"] = crate["name"]
        doc["track_order"] = track_order
        doc["slots"] = slots
        return doc

    # Fresh Bundle with no saved Reroll session yet: build locked tracks from items.
    track_order: list[str] = []
    slots: dict[str, Any] = {}
    existing_ids: set[str] = set()
    detected_bpm: float | None = None
    detected_key: str | None = None
    detected_style: str | None = None

    for item in items:
        tid, slot = sample_to_reroll_slot(item, existing_ids)
        track_order.append(tid)
        slots[tid] = slot
        if detected_bpm is None and item.get("bpm"):
            detected_bpm = float(item["bpm"])
        if detected_key is None and item.get("musical_key"):
            k = str(item["musical_key"])
            detected_key = f"{k[:-1]} minor" if k.endswith("m") else f"{k} major"
        if detected_style is None and item.get("genres"):
            detected_style = str(item["genres"][0]).title()

    bpm = int(round(detected_bpm)) if detected_bpm and 60 <= detected_bpm <= 200 else int(default_bpm)
    return {
        "crate_id": crate["id"],
        "name": crate["name"],
        "bpm": bpm,
        "bars": 4 if len(track_order) else 1,
        "key": detected_key or default_key,
        "style": detected_style or default_style,
        "track_order": track_order,
        "slots": slots,
        "options": {},
        "progression": None,
        "from_bundle": True,
    }


def save_reroll_session_to_bundle(
    conn: sqlite3.Connection,
    *,
    name: str,
    session: dict[str, Any],
    crate_id: int | None = None,
) -> dict[str, Any]:
    """Persist a Reroll session onto a Hoarder Bundle and sync its tracks into crate_items."""
    if crate_id is None:
        created = create_crate(conn, name)
        crate_id = int(created["id"])
    slots = session.get("slots") or {}
    paths: list[str] = []
    for tid in session.get("track_order") or []:
        slot = slots.get(tid)
        if isinstance(slot, dict) and slot.get("path") and not slot.get("empty"):
            paths.append(str(slot["path"]))
    saved = set_crate_session(conn, crate_id, session, sync_paths=paths)
    if saved is None:
        raise ValueError("bundle not found")
    return saved
