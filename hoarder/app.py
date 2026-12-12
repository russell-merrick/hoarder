"""Local sample browser. Serves the catalog and the original files."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import tempfile
import uuid
import wave
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from hoarder import __version__, telemetry
from hoarder.clipboard import copy_file
from hoarder.db import (
    EXCLUDED_CLAUSE,
    add_to_crate,
    backfill_roles,
    catalog_folder_samples,
    catalog_tree,
    connect,
    counts_by_root,
    create_crate,
    delete_crate,
    get_crate_items,
    get_sample,
    init_db,
    list_crates,
    normalize_folder,
    query_samples,
    random_sample,
    remove_from_crate,
    row_dict,
    set_folder_excluded,
    set_sample_favorite,
    set_sample_tags,
    visible_ids,
)
from hoarder.genres import GENRE_ORDER
from hoarder.genres import GENRE_SET
from hoarder.genres import decode as decode_genres
from hoarder.link import REPEATS, STRETCHES, LinkDown, LinkServer, compose_preview, empty_snapshot, repeat_seconds
from hoarder.livebpm import project_status
from hoarder.resample.router import create_resample_router
from hoarder.reroll.router import create_reroll_router
from hoarder.roles import ROLE_ORDER
from hoarder.roles import ROLE_SET
from hoarder.roles import decode as decode_roles
from hoarder.desktop import pick_folder_dialog
from hoarder.paths import default_db_path, default_roots_file, static_dir
from hoarder.stretch import browser_wav, match_sample
from hoarder.roots import (
    PRESET_EXT,
    Root,
    add_root_folder,
    is_under_root,
    load_studio_roots,
    preview_path_for,
    remove_root_folder,
)
from hoarder.scan import start_scan, state
from hoarder.serum_meta import is_serum_preset
from hoarder.updater import check_for_update, download_and_launch_installer

STATIC = static_dir()
DEFAULT_DB = default_db_path()

def reveal_command(path: Path) -> str | list[str]:
    """Command that shows this file in the system file manager."""
    if sys.platform == "darwin":
        return ["open", "-R", str(path)]
    # Quote only the path. Quoting "/select,path" as one token makes Explorer
    # ignore the switch and open Documents whenever the path has a space.
    return f'explorer.exe /select,"{path}"'


def reveal_folder_command(path: Path) -> str | list[str]:
    """Command that opens this folder in the system file manager."""
    if sys.platform == "darwin":
        return ["open", str(path)]
    return f'explorer.exe "{path}"'


def reveal_file(path: Path) -> None:
    subprocess.Popen(reveal_command(path))


def reveal_folder(path: Path) -> None:
    subprocess.Popen(reveal_folder_command(path))


MIME = {
    ".wav": "audio/wav",
    ".aif": "audio/aiff",
    ".aiff": "audio/aiff",
    ".flac": "audio/flac",
    ".mp3": "audio/mpeg",
    ".ogg": "audio/ogg",
    ".opus": "audio/ogg",
    ".caf": "audio/x-caf",
    ".rex": "application/octet-stream",
    ".rx2": "application/octet-stream",
}


def create_app(
    db_path: Path | None = None,
    roots: tuple[Root, ...] | list[Root] | None = None,
    *,
    roots_file: Path | None = None,
    scan_on_start: bool = True,
    link_port: int | None = None,
) -> FastAPI:
    database = Path(db_path) if db_path is not None else default_db_path()
    configured_roots_file = Path(roots_file) if roots_file is not None else default_roots_file()
    library_roots = tuple(roots) if roots is not None else load_studio_roots(path=configured_roots_file, db_path=database)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        init_db(database)
        backfill_roles(database)
        link = None
        if link_port is not None:
            link = LinkServer(port=link_port)
            await link.start()
            _app.state.link = link
        if scan_on_start:
            start_scan(database, _app.state.roots)
        try:
            yield
        finally:
            if link is not None:
                await link.stop()

    app = FastAPI(title="hoarder", lifespan=lifespan)
    app.state.db_path = database
    app.state.roots_file = configured_roots_file
    app.state.roots = library_roots

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})

    @app.get("/views/resample")
    def view_resample() -> FileResponse:
        return FileResponse(STATIC / "resample" / "index.html", headers={"Cache-Control": "no-cache"})

    @app.get("/views/reroll")
    def view_reroll() -> FileResponse:
        return FileResponse(STATIC / "reroll" / "index.html", headers={"Cache-Control": "no-cache"})

    @app.get("/api/status")
    def status() -> dict:
        with state.lock:
            scanning = state.scanning
            seen = state.seen
            updated = state.updated
            errors = state.errors
            error = state.error
            offline = list(state.offline)
        conn = connect(database)
        try:
            by_root = counts_by_root(conn)
            active = conn.execute(
                f"SELECT COUNT(*) AS n FROM samples WHERE dupe = 0 AND {EXCLUDED_CLAUSE}"
            ).fetchone()["n"]
            excluded_count = conn.execute("SELECT COUNT(*) AS n FROM excluded_folders").fetchone()["n"]
        finally:
            conn.close()
        return {
            "version": __version__,
            "scanning": scanning,
            "seen": seen,
            "updated": updated,
            "errors": errors,
            "error": error,
            "offline": offline,
            "samples": sum(by_root.values()),
            "active": active,
            "excluded_folders": excluded_count,
            "by_root": by_root,
            "roots": [
                {
                    "id": root.id,
                    "label": root.label,
                    "path": str(root.path),
                    "online": root.id not in offline and root.path.is_dir(),
                    "count": by_root.get(root.id, 0),
                }
                for root in app.state.roots
            ],
        }

    @app.get("/api/telemetry")
    def api_telemetry_get() -> dict:
        return {"enabled": telemetry.is_enabled()}

    @app.post("/api/telemetry")
    def api_telemetry_set(body: dict) -> dict:
        return telemetry.set_enabled(bool(body.get("enabled", True)))

    @app.get("/api/update/check")
    async def api_update_check(force: bool = False) -> dict:
        return await asyncio.to_thread(check_for_update, force=force)

    @app.post("/api/update/apply")
    async def api_update_apply() -> dict:
        info = await asyncio.to_thread(check_for_update, force=True)
        if not info.get("ok"):
            raise HTTPException(502, info.get("error") or "Could not reach GitHub Releases.")
        if not info.get("update_available"):
            return {"ok": True, "installing": False, "up_to_date": True, "version": info.get("current_version")}
        if not info.get("can_auto_install"):
            return {
                "ok": True,
                "installing": False,
                "release_url": info.get("release_url"),
                "asset_url": info.get("asset_url"),
                "version": info.get("latest_version"),
            }
        try:
            await asyncio.to_thread(
                download_and_launch_installer,
                str(info["asset_url"]),
                str(info["asset_name"]),
            )
        except Exception as exc:
            raise HTTPException(500, f"Update failed: {exc}") from exc

        telemetry.track("hoarder_update_apply", target_version=info.get("latest_version"))
        loop = asyncio.get_running_loop()
        loop.call_later(0.6, os._exit, 0)
        return {"ok": True, "installing": True, "version": info.get("latest_version")}

    @app.post("/api/roots/pick")
    async def api_roots_pick() -> dict:
        chosen = await asyncio.to_thread(pick_folder_dialog)
        if not chosen:
            return {"ok": False, "cancelled": True, "path": None}
        return {"ok": True, "cancelled": False, "path": chosen}

    @app.post("/api/roots")
    def api_roots_add(body: RootAdd) -> dict:
        try:
            added = add_root_folder(body.path, label=body.label, path=app.state.roots_file)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        app.state.roots = load_studio_roots(path=app.state.roots_file, db_path=database)
        start_scan(database, app.state.roots)
        return {
            "ok": True,
            "root": {"id": added.id, "label": added.label, "path": str(added.path)},
            "roots": [{"id": r.id, "label": r.label, "path": str(r.path)} for r in app.state.roots],
        }

    @app.delete("/api/roots/{root_id}")
    def api_roots_remove(root_id: str) -> dict:
        removed = remove_root_folder(root_id, path=app.state.roots_file)
        if not removed:
            raise HTTPException(404, "root folder not found in roots.json")
        conn = connect(database)
        try:
            conn.execute("DELETE FROM samples WHERE root = ?", (root_id,))
            conn.commit()
        finally:
            conn.close()
        app.state.roots = load_studio_roots(path=app.state.roots_file, db_path=database)
        return {
            "ok": True,
            "roots": [{"id": r.id, "label": r.label, "path": str(r.path)} for r in app.state.roots],
        }

    @app.post("/api/rescan")
    def rescan() -> dict:
        if not start_scan(database, app.state.roots):
            raise HTTPException(409, "scan already running")
        return {"scanning": True}

    @app.get("/api/catalog/tree")
    def api_catalog_tree(q: str = "") -> dict:
        conn = connect(database)
        try:
            return catalog_tree(conn, app.state.roots, q=q)
        finally:
            conn.close()

    @app.get("/api/catalog/samples")
    def api_catalog_samples(
        root: str,
        folder: str = "",
        q: str = "",
        limit: int = Query(1000, ge=1, le=5000),
    ) -> dict:
        conn = connect(database)
        try:
            total, rows = catalog_folder_samples(conn, root, folder, q=q, limit=limit)
        finally:
            conn.close()
        return {
            "total": total,
            "items": [_public_sample(row_dict(row)) for row in rows],
        }

    @app.post("/api/catalog/exclude")
    def api_catalog_exclude(body: FolderExclude) -> dict:
        conn = connect(database)
        try:
            excluded = set_folder_excluded(conn, body.root, body.folder, body.excluded)
        finally:
            conn.close()
        return {"ok": True, "excluded": excluded}

    @app.post("/api/catalog/reveal")
    def api_catalog_reveal(request: Request, body: FolderReveal) -> dict:
        target = _resolve_folder(request, body.root, body.folder)
        reveal_folder(target)
        return {"ok": True}

    @app.get("/api/samples")
    def samples(
        q: str = "",
        root: str = "",
        pack: str = "",
        kind: str = "",
        roles: str = "",
        exclude_roles: str = "",
        genres: str = "",
        exclude_genres: str = "",
        unique: bool = False,
        favorite: bool = False,
        min_sec: float | None = None,
        max_sec: float | None = None,
        min_bpm: float | None = None,
        max_bpm: float | None = None,
        key: str = "",
        sort: str = "name",
        direction: str = "asc",
        seed: int | None = None,
        limit: int = Query(80, ge=1, le=1000),
        offset: int = Query(0, ge=0),
    ) -> dict:
        if min_sec is not None and min_sec < 0:
            raise HTTPException(400, "min_sec must be >= 0")
        if max_sec is not None and max_sec < 0:
            raise HTTPException(400, "max_sec must be >= 0")
        if min_bpm is not None and min_bpm < 0:
            raise HTTPException(400, "min_bpm must be >= 0")
        if max_bpm is not None and max_bpm < 0:
            raise HTTPException(400, "max_bpm must be >= 0")
        if direction not in {"asc", "desc"}:
            direction = "asc"
        if min_sec is not None and max_sec is not None and min_sec > max_sec:
            return {"total": 0, "offset": offset, "limit": limit, "items": []}
        conn = connect(database)
        try:
            total, rows = query_samples(
                conn,
                q=q,
                root=root,
                pack=pack,
                kind=kind,
                min_sec=min_sec,
                max_sec=max_sec,
                min_bpm=min_bpm,
                max_bpm=max_bpm,
                key=key,
                roles=roles,
                exclude_roles=exclude_roles,
                genres=genres,
                exclude_genres=exclude_genres,
                unique_names=unique,
                favorites_only=favorite,
                sort=sort,
                direction=direction,
                seed=seed,
                limit=limit,
                offset=offset,
            )
        finally:
            conn.close()
        items = []
        for row in rows:
            items.append(_public_sample(row_dict(row)))
        return {
            "total": total,
            "offset": offset,
            "limit": limit,
            "items": items,
        }

    @app.get("/api/samples/random")
    def sample_random(
        q: str = "",
        root: str = "",
        pack: str = "",
        kind: str = "",
        roles: str = "",
        exclude_roles: str = "",
        genres: str = "",
        exclude_genres: str = "",
        unique: bool = False,
        favorite: bool = False,
        min_sec: float | None = None,
        max_sec: float | None = None,
        min_bpm: float | None = None,
        max_bpm: float | None = None,
        key: str = "",
        exclude: int | None = None,
    ) -> dict:
        if min_sec is not None and min_sec < 0:
            raise HTTPException(400, "min_sec must be >= 0")
        if max_sec is not None and max_sec < 0:
            raise HTTPException(400, "max_sec must be >= 0")
        if min_bpm is not None and min_bpm < 0:
            raise HTTPException(400, "min_bpm must be >= 0")
        if max_bpm is not None and max_bpm < 0:
            raise HTTPException(400, "max_bpm must be >= 0")
        if min_sec is not None and max_sec is not None and min_sec > max_sec:
            return {"item": None}
        conn = connect(database)
        try:
            row = random_sample(
                conn,
                q=q,
                root=root,
                pack=pack,
                kind=kind,
                min_sec=min_sec,
                max_sec=max_sec,
                min_bpm=min_bpm,
                max_bpm=max_bpm,
                key=key,
                roles=roles,
                exclude_roles=exclude_roles,
                genres=genres,
                exclude_genres=exclude_genres,
                unique_names=unique,
                favorites_only=favorite,
                exclude_id=exclude,
            )
        finally:
            conn.close()
        return {"item": _public_sample(row_dict(row)) if row is not None else None}

    @app.get("/api/project")
    def project(request: Request) -> dict:
        link = getattr(request.app.state, "link", None)
        snap = link.snapshot() if link is not None else empty_snapshot()
        if snap["connected"] and snap["bpm"]:
            return {
                "running": True,
                "bpm": snap["bpm"],
                "name": snap["host"] or "",
                "path": "",
                "link": snap,
            }
        status = dict(project_status())
        status["link"] = snap
        return status

    @app.get("/api/link")
    def link_status(request: Request) -> dict:
        link = getattr(request.app.state, "link", None)
        if link is None:
            return empty_snapshot()
        return link.snapshot()

    @app.post("/api/link/arm")
    async def link_arm(request: Request, body: LinkArm) -> dict:
        link = _link(request)
        try:
            if body.on:
                await link.arm()
            else:
                await link.disarm()
        except LinkDown as exc:
            raise HTTPException(409, str(exc)) from exc
        return link.snapshot()

    @app.post("/api/link/stop")
    async def link_stop(request: Request) -> dict:
        link = _link(request)
        try:
            await link.stop_preview()
        except LinkDown as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"ok": True}

    @app.post("/api/link/preview")
    async def link_preview(request: Request, body: LinkPreview) -> dict:
        link = _link(request)
        if body.stretch not in {0.5, 1, 2}:
            raise HTTPException(400, "stretch must be 0.5, 1, or 2")
        snap = link.snapshot()
        if not snap["connected"] or not snap["armed"]:
            raise HTTPException(409, "link is off")
        row, path = _load(request, body.id)
        audio_path = _audio_source(path)
        try:
            message = await asyncio.to_thread(
                compose_preview,
                audio_path,
                semitones=body.semitones,
                project_bpm=body.bpm,
                sample_bpm=row["bpm"],
                duration=row["duration"],
                loop=_loops(row),
                stretch=float(body.stretch),
                repeat=body.repeat,
            )
            await link.publish_preview(message)
        except LinkDown as exc:
            raise HTTPException(409, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {
            "ok": True,
            "path": message["path"],
            "loop": message["loop"],
            "beats": message["beats"],
            "bpm": message.get("bpm"),
            "repeat": message.get("repeat"),
        }

    @app.get("/api/samples/{sample_id}/file")
    def sample_file(
        sample_id: int,
        request: Request,
        semitones: int = Query(0, ge=-12, le=12),
        bpm: float | None = Query(None, ge=40, le=250),
        stretch: float = Query(1.0),
        repeat: str | None = Query(None),
        meter: int = Query(4, ge=1, le=32),
    ):
        if stretch not in STRETCHES:
            raise HTTPException(400, "stretch must be 0.5, 1, or 2")
        repeat_val = repeat or None
        if repeat_val is not None and repeat_val not in REPEATS:
            raise HTTPException(400, "unknown repeat rate")
        row, path = _load(request, sample_id)
        if path.suffix.lower() in PRESET_EXT:
            return FileResponse(
                path,
                media_type="application/octet-stream",
                filename=path.name,
                content_disposition_type="inline",
            )
        if repeat_val:
            body = SampleCopy(
                semitones=semitones,
                bpm=bpm,
                stretch=float(stretch),
                repeat=repeat_val,
                meter=meter,
            )
            try:
                dest = _export_sample(request, sample_id, body)
            except ValueError as exc:
                raise HTTPException(415, str(exc)) from exc
            return FileResponse(
                dest,
                media_type="audio/wav",
                filename=dest.name,
                content_disposition_type="inline",
            )
        matched = _matched(path, semitones, bpm, row["bpm"], float(stretch))
        if matched is None:
            return FileResponse(
                path,
                media_type=MIME.get(path.suffix.lower(), "application/octet-stream"),
                filename=path.name,
                content_disposition_type="inline",
            )
        filename = _matched_name(path, semitones, bpm, row["bpm"], float(stretch))
        return Response(
            content=matched,
            media_type="audio/wav",
            headers={"Content-Disposition": _disposition(filename)},
        )

    @app.post("/api/samples/{sample_id}/reveal")
    def reveal_sample(sample_id: int, request: Request) -> dict:
        _row, path = _load(request, sample_id)
        reveal_file(path)
        return {"ok": True}

    @app.post("/api/samples/{sample_id}/tags")
    def sample_tags(sample_id: int, request: Request, body: SampleTags) -> dict:
        _known_tags(body.roles, ROLE_SET)
        _known_tags(body.genres, GENRE_SET)
        conn = connect(request.app.state.db_path)
        try:
            saved = set_sample_tags(conn, sample_id, body.roles, body.genres)
        finally:
            conn.close()
        if saved is None:
            raise HTTPException(404, "sample not in the catalog")
        return saved

    @app.post("/api/samples/{sample_id}/favorite")
    def sample_favorite(sample_id: int, request: Request, body: SampleFavorite) -> dict:
        conn = connect(request.app.state.db_path)
        try:
            saved = set_sample_favorite(conn, sample_id, body.favorite)
        finally:
            conn.close()
        if saved is None:
            raise HTTPException(404, "sample not in the catalog")
        return {"id": sample_id, "favorite": saved}

    @app.post("/api/samples/{sample_id}/copy")
    async def copy_sample(sample_id: int, request: Request, body: SampleCopy) -> dict:
        try:
            dest = await asyncio.to_thread(_export_sample, request, sample_id, body)
        except ValueError as exc:
            raise HTTPException(415, str(exc)) from exc
        try:
            await asyncio.to_thread(copy_file, dest)
        except OSError as exc:
            code = 501 if sys.platform not in {"win32", "darwin"} else 500
            raise HTTPException(code, "couldn't put the file on the clipboard") from exc
        return {"ok": True, "path": str(dest), "name": dest.name}

    @app.post("/api/samples/{sample_id}/drag")
    async def drag_sample(sample_id: int, request: Request, body: SampleCopy) -> dict:
        if sys.platform != "win32":
            raise HTTPException(501, "file drag is only available on Windows")
        try:
            dest, effect = await asyncio.to_thread(_drag_sample, request, sample_id, body)
        except ValueError as exc:
            raise HTTPException(415, str(exc)) from exc
        except OSError as exc:
            raise HTTPException(500, "couldn't drag the file") from exc
        return {"ok": True, "path": str(dest), "name": dest.name, "effect": effect}

    @app.get("/api/samples/{sample_id}/preview")
    def sample_preview(
        sample_id: int,
        request: Request,
        semitones: int = Query(0, ge=-12, le=12),
        bpm: float | None = Query(None, ge=40, le=250),
        stretch: float = Query(1.0),
    ):
        if stretch not in STRETCHES:
            raise HTTPException(400, "stretch must be 0.5, 1, or 2")
        row, path = _load(request, sample_id)
        audio_path = _audio_source(path)
        matched = _matched(audio_path, semitones, bpm, row["bpm"], float(stretch))
        if matched is not None:
            return Response(
                content=matched,
                media_type="audio/wav",
                headers={"Content-Disposition": 'inline; filename="preview.wav"'},
            )
        ext = audio_path.suffix.lower()
        if ext in {".aif", ".aiff", ".caf"}:
            try:
                wav = browser_wav(audio_path)
            except ValueError as exc:
                raise HTTPException(415, str(exc)) from exc
            return Response(
                content=wav,
                media_type="audio/wav",
                headers={"Content-Disposition": 'inline; filename="preview.wav"'},
            )
        return FileResponse(
            audio_path,
            media_type=MIME.get(ext, "application/octet-stream"),
            filename=audio_path.name,
            content_disposition_type="inline",
        )

    @app.get("/api/crates")
    def api_crates_list() -> dict:
        conn = connect(database)
        try:
            return {"crates": list_crates(conn)}
        finally:
            conn.close()

    @app.post("/api/crates")
    def api_crates_create(body: CrateCreate) -> dict:
        conn = connect(database)
        try:
            return create_crate(conn, body.name)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        finally:
            conn.close()

    @app.delete("/api/crates/{crate_id}")
    def api_crates_delete(crate_id: int) -> dict:
        conn = connect(database)
        try:
            ok = delete_crate(conn, crate_id)
        finally:
            conn.close()
        if not ok:
            raise HTTPException(404, "crate not found")
        return {"ok": True}

    @app.get("/api/crates/{crate_id}/items")
    def api_crate_items(crate_id: int) -> dict:
        conn = connect(database)
        try:
            rows = get_crate_items(conn, crate_id)
        finally:
            conn.close()
        return {"items": [_public_sample(row_dict(row)) for row in rows]}

    @app.post("/api/crates/{crate_id}/items")
    def api_crate_add(crate_id: int, body: CrateItemAdd) -> dict:
        conn = connect(database)
        try:
            ok = add_to_crate(conn, crate_id, body.sample_id)
        finally:
            conn.close()
        if not ok:
            raise HTTPException(404, "crate or sample not found")
        return {"ok": True}

    @app.delete("/api/crates/{crate_id}/items/{sample_id}")
    def api_crate_remove(crate_id: int, sample_id: int) -> dict:
        conn = connect(database)
        try:
            ok = remove_from_crate(conn, crate_id, sample_id)
        finally:
            conn.close()
        if not ok:
            raise HTTPException(404, "item not in crate")
        return {"ok": True}

    app.include_router(create_resample_router())
    app.include_router(create_reroll_router())
    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app


def _matched(
    path: Path,
    semitones: int,
    bpm: float | None,
    sample_bpm: float | None,
    stretch: float = 1.0,
) -> bytes | None:
    try:
        return match_sample(path, semitones, bpm, sample_bpm, stretch)
    except ValueError as exc:
        raise HTTPException(415, str(exc)) from exc


def _matched_name(
    path: Path,
    semitones: int,
    bpm: float | None,
    sample_bpm: float | None,
    stretch: float = 1.0,
) -> str:
    bits = [path.stem]
    if semitones:
        bits.append(f"{'+' if semitones > 0 else ''}{semitones}")
    if bpm and sample_bpm:
        bits.append(f"{bpm:g}bpm")
    if stretch == 0.5:
        bits.append("half")
    elif stretch == 2:
        bits.append("2x")
    return f"{' '.join(bits)}.wav"


_REPEAT_NAME = {
    "1/16": "16th",
    "1/8": "8th",
    "1/4": "quarter",
    "1/2": "half-note",
    "1bar": "1bar",
    "2bar": "2bar",
    "4bar": "4bar",
}


def _copy_name(
    path: Path,
    semitones: int,
    bpm: float | None,
    sample_bpm: float | None,
    stretch: float,
    repeat: str | None = None,
) -> str:
    stem = _matched_name(path, semitones, bpm, sample_bpm)[:-4]
    label = _REPEAT_NAME.get(repeat or "")
    if label:
        stem = f"{stem} {label}"
    if stretch == 0.5:
        stem = f"{stem} half"
    elif stretch == 2:
        stem = f"{stem} 2x"
    cleaned = "".join(ch if ch not in '<>:"/\\|?*' else " " for ch in stem)
    cleaned = " ".join(cleaned.split())[:80] or "sample"
    return f"{cleaned}.wav"


def _trim_wav(path: Path, seconds: float) -> Path:
    """A new wav of the first `seconds`, or the same path when it is already shorter."""
    with wave.open(str(path), "rb") as src:
        rate = src.getframerate() or 1
        frames = src.getnframes()
        keep = max(1, int(round(seconds * rate)))
        if keep >= frames:
            return path
        channels = src.getnchannels()
        width = src.getsampwidth()
        rate = src.getframerate() or 1
        data = src.readframes(keep)
    directory = Path(tempfile.gettempdir()) / "hoarder-link"
    directory.mkdir(parents=True, exist_ok=True)
    dest = directory / f"{uuid.uuid4().hex}.wav"
    with wave.open(str(dest), "wb") as out:
        out.setnchannels(channels)
        out.setsampwidth(width)
        out.setframerate(rate)
        out.writeframes(data)
    return dest


def _export_sample(request: Request, sample_id: int, body: SampleCopy) -> Path:
    if body.stretch not in STRETCHES:
        raise HTTPException(400, "stretch must be 0.5, 1, or 2")
    repeat = body.repeat or None
    if repeat is not None and repeat not in REPEATS:
        raise HTTPException(400, "unknown repeat rate")
    row, source = _load(request, sample_id)
    if source.suffix.lower() in PRESET_EXT:
        return source
    message = compose_preview(
        source,
        semitones=body.semitones,
        project_bpm=body.bpm,
        sample_bpm=row["bpm"],
        duration=row["duration"],
        loop=False,
        stretch=float(body.stretch),
        repeat=repeat,
    )
    rendered = Path(message["path"])
    seconds = repeat_seconds(repeat, message.get("bpm"), body.meter)
    if seconds:
        rendered = _trim_wav(rendered, seconds)
    name = _copy_name(source, body.semitones, body.bpm, row["bpm"], float(body.stretch), repeat)
    return _place_copy(rendered, source, name)


def _drag_sample(request: Request, sample_id: int, body: SampleCopy) -> tuple[Path, int]:
    from hoarder.dragdrop import drag_file

    dest = _export_sample(request, sample_id, body)
    return dest, drag_file(dest)


def _place_copy(rendered: Path, source: Path, name: str) -> Path:
    """Keep an unmodified sample where it is. A render gets a readable temp name."""
    if rendered.resolve() == source.resolve():
        return source
    directory = Path(tempfile.gettempdir()) / "hoarder-link"
    directory.mkdir(parents=True, exist_ok=True)
    dest = directory / name
    if dest.resolve() != rendered.resolve():
        data = rendered.read_bytes()
        try:
            if not dest.is_file() or dest.read_bytes() != data:
                dest.write_bytes(data)
        except PermissionError:
            # Ableton may still hold a lock on a previously dropped temp file.
            stem = Path(name).stem
            suffix = Path(name).suffix
            for index in range(2, 100):
                candidate = directory / f"{stem} ({index}){suffix}"
                try:
                    if not candidate.is_file() or candidate.read_bytes() != data:
                        candidate.write_bytes(data)
                    return candidate
                except PermissionError:
                    continue
            return rendered
    return dest


def _disposition(filename: str) -> str:
    """Content-Disposition for any filename. A plain header can't carry "–" or
    non-Latin text, so those go in the UTF-8 form, as FileResponse does."""
    encoded = quote(filename)
    if encoded == filename:
        return f'inline; filename="{filename}"'
    return f"inline; filename*=utf-8''{encoded}"


class LinkArm(BaseModel):
    on: bool


class LinkPreview(BaseModel):
    id: int
    semitones: int = Field(0, ge=-12, le=12)
    bpm: float | None = Field(None, ge=1, le=999)
    stretch: float = 1
    repeat: str | None = None


class SampleTags(BaseModel):
    roles: list[str] = []
    genres: list[str] = []


class SampleFavorite(BaseModel):
    favorite: bool


class CrateCreate(BaseModel):
    name: str


class CrateItemAdd(BaseModel):
    sample_id: int


class FolderExclude(BaseModel):
    root: str
    folder: str = ""
    excluded: bool


class FolderReveal(BaseModel):
    root: str
    folder: str = ""


class RootAdd(BaseModel):
    path: str
    label: str | None = None


class SampleCopy(BaseModel):
    semitones: int = Field(0, ge=-12, le=12)
    bpm: float | None = Field(None, ge=1, le=999)
    stretch: float = 1
    repeat: str | None = None
    meter: int = Field(4, ge=1, le=32)


def _link(request: Request) -> LinkServer:
    link = getattr(request.app.state, "link", None)
    if link is None:
        raise HTTPException(503, "link is not running")
    return link


def _public_sample(item: dict) -> dict:
    """Tags the row shows: the guess, plus additions, minus removals."""
    item["roles"] = visible_ids(
        item.get("roles") or "",
        item.get("role_add") or "",
        item.get("role_remove") or "",
        decode_roles,
        ROLE_ORDER,
    )
    item["genres"] = visible_ids(
        item.get("genres") or "",
        item.get("genre_add") or "",
        item.get("genre_remove") or "",
        decode_genres,
        GENRE_ORDER,
    )
    for column in ("role_add", "role_remove", "genre_add", "genre_remove"):
        item.pop(column, None)
    item["key"] = item.pop("musical_key", None) or ""
    item["favorite"] = bool(item.get("favorite"))
    ext_low = str(item.get("ext") or "").lower()
    is_preset = ext_low in PRESET_EXT
    item["is_preset"] = is_preset
    item["is_serum"] = is_serum_preset(ext_low, str(item.get("path") or ""))
    if is_preset:
        item["has_preview"] = preview_path_for(item.get("path") or "").is_file() or item["is_serum"]
    return item


def _preview_notes_for_preset(path: Path) -> list[dict]:
    blob = str(path).lower()
    if any(k in blob for k in ("bass", "808", "sub")):
        return [{"pitch": 36, "velocity": 108, "start_sec": 0.0, "duration_sec": 1.4}]
    if any(k in blob for k in ("pad", "chord", "keys", "piano", "organ", "string", "pluck", "bell")):
        return [
            {"pitch": p, "velocity": 96, "start_sec": 0.0, "duration_sec": 1.5}
            for p in (60, 63, 67)
        ]
    return [
        {"pitch": 60, "velocity": 104, "start_sec": 0.0, "duration_sec": 0.45},
        {"pitch": 63, "velocity": 100, "start_sec": 0.5, "duration_sec": 0.45},
        {"pitch": 67, "velocity": 106, "start_sec": 1.0, "duration_sec": 0.75},
    ]


def _render_serum_preview(preset_path: Path, wav_out: Path) -> Path | None:
    try:
        from hoarder.reroll.router import _run_host_cli

        wav_out.parent.mkdir(parents=True, exist_ok=True)
        res = _run_host_cli(
            {
                "fxp": str(preset_path.resolve()),
                "notes": _preview_notes_for_preset(preset_path),
                "bpm": 120.0,
                "bars": 1,
                "out": str(wav_out),
                "use_cache": False,
            },
            timeout=45,
        )
        if res.get("ok") and wav_out.is_file():
            return wav_out
    except Exception:
        return None
    return None


def _audio_source(path: Path) -> Path:
    if path.suffix.lower() in PRESET_EXT:
        wav = preview_path_for(path)
        if not wav.is_file() and is_serum_preset(path.suffix.lower(), str(path)):
            rendered = _render_serum_preview(path, wav)
            if rendered is not None:
                return rendered
        if not wav.is_file():
            raise HTTPException(
                404,
                "preset preview WAV not rendered yet (run `abl presets render-previews`)",
            )
        return wav
    return path


def _loops(row: dict) -> bool:
    return "loop" in visible_ids(
        row.get("roles") or "",
        row.get("role_add") or "",
        row.get("role_remove") or "",
        decode_roles,
        ROLE_ORDER,
    )


def _known_tags(raw: list[str], allowed: frozenset[str]) -> list[str]:
    chosen: list[str] = []
    for item in raw:
        tag = str(item).strip().lower()
        if tag not in allowed:
            raise HTTPException(400, "unknown tag")
        if tag not in chosen:
            chosen.append(tag)
    return chosen


def _load(request: Request, sample_id: int) -> tuple[dict, Path]:
    app = request.app
    conn = connect(app.state.db_path)
    try:
        row = get_sample(conn, sample_id)
    finally:
        conn.close()
    if row is None:
        raise HTTPException(404, "sample not in the catalog")
    path = Path(row["path"])
    if not is_under_root(path, app.state.roots):
        raise HTTPException(403, "path is outside the library")
    if not path.is_file():
        raise HTTPException(404, "sample file is missing")
    return row_dict(row), path


def _resolve_folder(request: Request, root_id: str, folder: str) -> Path:
    """Resolve a catalog (root, folder) pair to a real directory inside the library."""
    app = request.app
    root = next((r for r in app.state.roots if r.id == root_id), None)
    if root is None:
        raise HTTPException(404, "folder root not found")
    norm = normalize_folder(folder)
    parts = [part for part in norm.split("/") if part] if norm else []
    if any(part == ".." for part in parts):
        raise HTTPException(403, "path is outside the library")
    candidates = [root.path.joinpath(*parts)] if parts else [root.path]
    if parts:
        # pack_and_folder strips a leading "packs" directory, so check under packs/ too.
        candidates.append(root.path.joinpath("packs", *parts))
        candidates.append(root.path.joinpath("Packs", *parts))
    for candidate in candidates:
        if is_under_root(candidate, app.state.roots) and candidate.is_dir():
            return candidate
    raise HTTPException(404, "folder is missing")


app = create_app(link_port=8771)
