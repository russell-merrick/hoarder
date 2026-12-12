"""Resampler FastAPI router backed by Hoarder's catalog, stretch, drag-drop, and Link."""

from __future__ import annotations

import asyncio
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Any

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel

from hoarder.clipboard import copy_file
from hoarder.db import (
    EXCLUDED_CLAUSE,
    add_to_crate,
    connect,
    delete_kit,
    get_crate_items,
    get_sample,
    index_single_file,
    list_kits,
    row_dict,
    save_kit,
)
from hoarder.dragdrop import drag_file
from hoarder.genres import GENRE_ORDER
from hoarder.genres import decode as decode_genres
from hoarder.keys import short_key_label
from hoarder.link import LinkDown
from hoarder.resample.analyze import analyzer_backend
from hoarder.resample.cache import analyze_cached
from hoarder.roles import ROLE_ORDER
from hoarder.roles import decode as decode_roles
from hoarder.roots import AUDIO_EXT, PRESET_EXT, default_bounces_dir, is_under_root, preview_path_for
from hoarder.stretch import browser_wav, ffmpeg_available, stretch_audio

SESSION_ROOT = Path(tempfile.gettempdir()) / "hoarder-resample-sessions"
SESSION_ROOT.mkdir(parents=True, exist_ok=True)

_DRUM_EXCLUDE = frozenset({"kick", "hat", "snare", "clap", "shaker", "tom", "cymbal", "perc", "fx", "riser", "build", "noise"})
_KIND_ROLES: dict[str, set[str]] = {
    "all": {"vocals", "chops", "pad", "lead", "bass", "synth", "keys", "pluck", "arp", "guitar", "stab"},
    "vocals": {"vocals", "chops"},
    "pad": {"pad", "vocals"},
    "lead": {"lead", "chops", "vocals"},
    "bass": {"bass", "808"},
    "synth": {"synth", "pad", "lead", "pluck", "arp", "keys", "stab"},
}


class KitSave(BaseModel):
    name: str
    data: dict[str, Any]


def _safe_wav_name(name: str) -> str:
    stem = Path(name or "resample.wav").name
    cleaned = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in stem)
    if not cleaned.lower().endswith(".wav"):
        cleaned += ".wav"
    return cleaned or "resample.wav"


def _session_registry(request: Request) -> dict[str, dict[str, Any]]:
    reg = getattr(request.app.state, "resample_sessions", None)
    if reg is None:
        reg = {}
        request.app.state.resample_sessions = reg
    return reg


def _open_session(
    request: Request,
    path: Path,
    *,
    filename: str,
    sample_id: int | None = None,
    known_key: str = "",
    known_bpm: float | None = None,
) -> dict[str, Any]:
    try:
        analysis, notes = analyze_cached(
            path,
            name=filename,
            known_key=known_key,
            known_bpm=known_bpm,
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, f"Could not read audio: {exc}") from exc
    sid = uuid.uuid4().hex[:12]
    _session_registry(request)[sid] = {
        "path": path.resolve(),
        "filename": filename,
        "sample_id": sample_id,
    }
    return {
        "session_id": sid,
        "sample_id": sample_id,
        "filename": filename,
        "duration_sec": analysis.duration_sec,
        "sample_rate": analysis.sample_rate,
        "channels": analysis.channels,
        "key_root": analysis.key_root,
        "key_mode": analysis.key_mode,
        "key_label": analysis.key_label(),
        "confidence": analysis.key_confidence,
        "alt_keys": analysis.alt_keys,
        "estimated_bpm": analysis.estimated_bpm,
        "source_url": f"/api/resample/source/{sid}",
        "notes": notes.get("notes", []),
        "note_unique": notes.get("unique", []),
        "analyzer": analyzer_backend(),
    }


def _row_visible_roles(row: dict[str, Any]) -> list[str]:
    have = set(decode_roles(row.get("roles") or ""))
    have.difference_update(decode_roles(row.get("role_remove") or ""))
    have.update(decode_roles(row.get("role_add") or ""))
    return [r for r in ROLE_ORDER if r in have]


def _row_visible_genres(row: dict[str, Any]) -> list[str]:
    have = set(decode_genres(row.get("genres") or ""))
    have.difference_update(decode_genres(row.get("genre_remove") or ""))
    have.update(decode_genres(row.get("genre_add") or ""))
    return [g for g in GENRE_ORDER if g in have]


def _pick_kind(roles: list[str]) -> str:
    rset = set(roles)
    if "vocals" in rset or "chops" in rset:
        if "pad" in rset:
            return "pad"
        if "lead" in rset or "chops" in rset:
            return "lead"
        return "vocal"
    if "bass" in rset or "808" in rset:
        return "bass"
    if rset & {"synth", "pad", "lead", "pluck", "arp", "keys", "stab", "guitar"}:
        return "synth"
    return "sample"


def create_resample_router() -> APIRouter:
    router = APIRouter(prefix="/api/resample", tags=["resample"])

    @router.get("/health")
    def health() -> dict[str, Any]:
        return {
            "ok": True,
            "analyzer": analyzer_backend(),
            "stretch": "ffmpeg-rubberband" if ffmpeg_available() else "web-audio",
        }

    @router.get("/catalog")
    def catalog_search(
        request: Request,
        q: str = "",
        kind: str = "all",
        favorite: bool = False,
        crate_id: int | None = None,
        limit: int = Query(80, ge=1, le=300),
        offset: int = Query(0, ge=0),
    ) -> dict[str, Any]:
        """Search Hoarder's catalog for pitched samples (or items from a Bundle)."""
        conn = connect(request.app.state.db_path)
        try:
            if crate_id is not None:
                raw_rows = [row_dict(r) for r in get_crate_items(conn, crate_id)]
            else:
                audio_marks = ",".join("?" for _ in AUDIO_EXT)
                clauses = [f"ext IN ({audio_marks})", "dupe = 0", EXCLUDED_CLAUSE]
                params: list[Any] = list(AUDIO_EXT)
                for word in q.split():
                    like = f"%{word}%"
                    clauses.append("(name LIKE ? OR folder LIKE ? OR pack LIKE ?)")
                    params.extend([like, like, like])
                if favorite:
                    clauses.append("favorite = 1")
                sql = (
                    "SELECT id, name, ext, root, pack, folder, path, duration, "
                    "roles, genres, role_add, role_remove, genre_add, genre_remove, "
                    "musical_key, bpm, favorite "
                    f"FROM samples WHERE {' AND '.join(clauses)} "
                    "ORDER BY favorite DESC, name COLLATE NOCASE ASC LIMIT 2500"
                )
                raw_rows = [row_dict(r) for r in conn.execute(sql, params).fetchall()]
        finally:
            conn.close()

        needles = [w.lower() for w in q.split() if w.strip()]
        wanted = _KIND_ROLES.get(kind)
        counts: dict[str, int] = {"vocal": 0, "pad": 0, "lead": 0, "bass": 0, "synth": 0}
        hits: list[dict[str, Any]] = []

        for row in raw_rows:
            if str(row.get("ext") or "").lower() in PRESET_EXT:
                continue
            if crate_id is not None and needles:
                blob = f"{row['name']} {row['folder']} {row['pack']}".lower()
                if any(n not in blob for n in needles):
                    continue
            roles = _row_visible_roles(row)
            rset = set(roles)
            is_vocal = bool(rset & {"vocals", "chops"})
            if kind != "any" and crate_id is None:
                if (rset & _DRUM_EXCLUDE) and not is_vocal:
                    continue
                if wanted is not None and not (rset & wanted):
                    continue
                # For bass/synth, prefer loops or melodic files > 1.2s so one-shots don't flood.
                dur = row.get("duration")
                if not is_vocal and "loop" not in rset and (dur is not None and dur < 1.2):
                    continue
            item_kind = _pick_kind(roles)
            if item_kind in counts:
                counts[item_kind] += 1
            hits.append(
                {
                    "id": int(row["id"]),
                    "name": row["name"],
                    "pack": row["pack"],
                    "folder": row["folder"],
                    "path": row["path"],
                    "duration": row.get("duration"),
                    "key": row.get("musical_key") or "",
                    "bpm": row.get("bpm"),
                    "favorite": bool(row.get("favorite")),
                    "kind": item_kind,
                    "roles": roles,
                    "genres": _row_visible_genres(row),
                }
            )

        page = hits[offset : offset + limit]
        return {
            "total": len(hits),
            "offset": offset,
            "limit": limit,
            "counts": counts,
            "hits": page,
        }

    @router.post("/open/{sample_id}")
    async def open_catalog_sample(sample_id: int, request: Request) -> dict[str, Any]:
        conn = connect(request.app.state.db_path)
        try:
            row = get_sample(conn, sample_id)
        finally:
            conn.close()
        if row is None:
            raise HTTPException(404, "sample not in catalog")
        data = row_dict(row)
        path = Path(data["path"])
        if not is_under_root(path, request.app.state.roots):
            raise HTTPException(403, "path is outside library")
        if path.suffix.lower() in PRESET_EXT:
            wav = preview_path_for(path)
            if not wav.is_file():
                raise HTTPException(400, "preset has no preview WAV to resample")
            path = wav
        if not path.is_file():
            raise HTTPException(404, "sample file missing on disk")
        return await asyncio.to_thread(
            _open_session,
            request,
            path,
            filename=data["name"],
            sample_id=int(data["id"]),
            known_key=data.get("musical_key") or "",
            known_bpm=data.get("bpm"),
        )

    @router.post("/open-path")
    async def open_by_path(request: Request, path: str = Form(...)) -> dict[str, Any]:
        target = Path(path).expanduser()
        if not is_under_root(target, request.app.state.roots):
            raise HTTPException(403, "path is outside library")
        if not target.is_file():
            raise HTTPException(404, "sample file not found")
        conn = connect(request.app.state.db_path)
        try:
            from hoarder.db import get_sample_by_path

            row = get_sample_by_path(conn, target)
        finally:
            conn.close()
        sid = int(row["id"]) if row is not None else None
        known_key = (row["musical_key"] or "") if row is not None else ""
        known_bpm = row["bpm"] if row is not None else None
        return await asyncio.to_thread(
            _open_session,
            request,
            target,
            filename=target.name,
            sample_id=sid,
            known_key=known_key,
            known_bpm=known_bpm,
        )

    @router.post("/upload")
    async def upload_sample(request: Request, file: UploadFile = File(...)) -> dict[str, Any]:
        suffix = Path(file.filename or "sample.wav").suffix or ".wav"
        sid_dir = SESSION_ROOT / uuid.uuid4().hex[:12]
        sid_dir.mkdir(parents=True, exist_ok=True)
        dest = sid_dir / f"source{suffix}"
        dest.write_bytes(await file.read())
        return await asyncio.to_thread(
            _open_session,
            request,
            dest,
            filename=file.filename or dest.name,
            sample_id=None,
        )

    @router.get("/source/{session_id}")
    async def session_source(
        session_id: str,
        request: Request,
        semitones: float = Query(0.0, ge=-12.0, le=12.0),
        formant: bool = Query(True),
    ):
        entry = _session_registry(request).get(session_id)
        if not entry:
            raise HTTPException(404, "Session expired. Pick the sample again.")
        path: Path = entry["path"]
        if not path.is_file():
            raise HTTPException(404, "Source file missing")
        if abs(semitones) > 1e-3:
            try:
                wav = await asyncio.to_thread(
                    stretch_audio,
                    path,
                    semitones=semitones,
                    tempo=1.0,
                    formant=formant,
                )
            except ValueError as exc:
                raise HTTPException(415, str(exc)) from exc
            return Response(content=wav, media_type="audio/wav")
        if path.suffix.lower() in {".aif", ".aiff", ".caf"}:
            wav = await asyncio.to_thread(browser_wav, path)
            return Response(content=wav, media_type="audio/wav")
        return FileResponse(path)

    @router.post("/bounce")
    async def save_bounce(
        request: Request,
        file: UploadFile = File(...),
        filename: str = Form("resample.wav"),
        bpm: float | None = Form(None),
        key_root: str = Form(""),
        key_mode: str = Form("minor"),
        crate_id: int | None = Form(None),
    ) -> dict[str, Any]:
        """Save a Resampler bounce into bounces/, index it into library.db, and optionally add to Bundle."""
        bounces_dir = default_bounces_dir(request.app.state.db_path) / "resampler"
        bounces_dir.mkdir(parents=True, exist_ok=True)
        name = _safe_wav_name(filename)
        dest = bounces_dir / name
        if dest.exists():
            dest = bounces_dir / f"{dest.stem}_{uuid.uuid4().hex[:6]}.wav"
        dest.write_bytes(await file.read())

        bounces_root = default_bounces_dir(request.app.state.db_path)
        # Ensure bounces root is authorized in app.state.roots for immediate playback/drag.
        roots = list(request.app.state.roots)
        if not is_under_root(dest, roots):
            from hoarder.roots import Root

            roots.append(Root("bounces", "Bounces", bounces_root))
            request.app.state.roots = tuple(roots)

        musical_key = short_key_label(key_root, key_mode) if key_root else None
        conn = connect(request.app.state.db_path)
        try:
            saved = index_single_file(
                conn,
                dest,
                root_id="bounces",
                root_path=bounces_root,
                pack="Resampler",
                folder="resampler",
                extra_roles=["chops", "loop"],
                musical_key=musical_key,
                bpm=bpm,
            )
            sample_id = int(saved["id"])
            added_to_crate = False
            if crate_id is not None:
                added_to_crate = add_to_crate(conn, crate_id, sample_id)
        finally:
            conn.close()

        from hoarder import telemetry

        telemetry.track("hoarder_resample_bounce", added_to_crate=added_to_crate)
        return {
            "ok": True,
            "id": sample_id,
            "name": dest.name,
            "path": str(dest.resolve()),
            "url": f"/api/samples/{sample_id}/file",
            "added_to_crate": added_to_crate,
        }

    @router.post("/bounce/{sample_id}/drag")
    async def drag_bounce(sample_id: int, request: Request) -> dict[str, Any]:
        if sys.platform != "win32":
            raise HTTPException(501, "native drag is only available on Windows")
        conn = connect(request.app.state.db_path)
        try:
            row = get_sample(conn, sample_id)
        finally:
            conn.close()
        if row is None:
            raise HTTPException(404, "bounce not found")
        path = Path(row["path"])
        if not path.is_file():
            raise HTTPException(404, "bounce file missing")
        effect = await asyncio.to_thread(drag_file, path)
        return {"ok": True, "path": str(path), "name": path.name, "effect": effect}

    @router.post("/bounce/{sample_id}/copy")
    async def copy_bounce(sample_id: int, request: Request) -> dict[str, Any]:
        conn = connect(request.app.state.db_path)
        try:
            row = get_sample(conn, sample_id)
        finally:
            conn.close()
        if row is None:
            raise HTTPException(404, "bounce not found")
        path = Path(row["path"])
        if not path.is_file():
            raise HTTPException(404, "bounce file missing")
        await asyncio.to_thread(copy_file, path)
        return {"ok": True, "path": str(path), "name": path.name}

    @router.post("/link-preview")
    async def resample_link_preview(
        request: Request,
        file: UploadFile = File(...),
        bpm: float = Form(128.0),
        bars: int = Form(1),
    ) -> dict[str, Any]:
        """Push a bounced Resampler loop to Hoarder Link so it plays locked to the DAW."""
        link = getattr(request.app.state, "link", None)
        if link is None:
            raise HTTPException(503, "link is not running")
        snap = link.snapshot()
        if not snap["connected"] or not snap["armed"]:
            raise HTTPException(409, "link is off")
        directory = Path(tempfile.gettempdir()) / "hoarder-link"
        directory.mkdir(parents=True, exist_ok=True)
        dest = directory / f"resample_{uuid.uuid4().hex[:12]}.wav"
        dest.write_bytes(await file.read())
        beats = float(max(1, bars)) * float(snap.get("meter", [4, 4])[0] or 4)
        message = {
            "type": "preview",
            "path": str(dest),
            "loop": True,
            "beats": beats,
            "bpm": float(snap.get("bpm") or bpm),
            "repeat": None,
        }
        try:
            await link.publish_preview(message)
        except LinkDown as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"ok": True, "path": str(dest), "beats": beats, "bpm": message["bpm"]}

    @router.get("/kits")
    def api_list_kits(request: Request) -> dict[str, Any]:
        conn = connect(request.app.state.db_path)
        try:
            return {"kits": list_kits(conn)}
        finally:
            conn.close()

    @router.post("/kits")
    def api_save_kit(request: Request, body: KitSave) -> dict[str, Any]:
        conn = connect(request.app.state.db_path)
        try:
            saved = save_kit(conn, body.name, body.data)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        finally:
            conn.close()
        return {"ok": True, "kit": saved}

    @router.delete("/kits/{name}")
    def api_delete_kit(name: str, request: Request) -> dict[str, Any]:
        conn = connect(request.app.state.db_path)
        try:
            ok = delete_kit(conn, name)
        finally:
            conn.close()
        if not ok:
            raise HTTPException(404, "kit not found")
        return {"ok": True}

    return router
