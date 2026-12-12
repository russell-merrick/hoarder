"""Reroll FastAPI router backed by Hoarder's SQLite catalog, Bundles, Rubber Band warp, and Link."""

from __future__ import annotations

import asyncio
import json
import mimetypes
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from hoarder import telemetry
from hoarder.db import connect, delete_crate, get_crate, list_crates
from hoarder.dragdrop import drag_file
from hoarder.link import LinkDown
from hoarder.reroll.bundle_bridge import (
    bundle_to_reroll_session,
    sample_to_reroll_slot,
    save_reroll_session_to_bundle,
)
from hoarder.reroll.catalog_bridge import load_catalog_from_hoarder
from hoarder.reroll.export_loop import ableton_user_library_samples, export_loop
from hoarder.reroll.generate import (
    catalog_style_suggestions,
    generate_loop,
    generate_tracks,
    reroll_slot,
)
from hoarder.reroll.harmony import (
    RECIPES,
    THEME_ROMANS,
    apply_edited_harmony,
    apply_harmony,
    dice_bass,
    dice_chords,
    dice_lead,
    reconcile_progression,
    validate_progression,
)
from hoarder.reroll.midi_util import transpose_semitones_from_name
from hoarder.reroll.render_sample_loop import parse_bpm_from_name
from hoarder.reroll.timing import LOOP_BARS
from hoarder.paths import data_root, is_frozen, serum_cache_dir
from hoarder.roots import AUDIO_EXT, default_bounces_dir, is_under_root
from hoarder.scan import start_scan
from hoarder.serum_meta import DEFAULT_SERUM_DIRS, is_serum_preset
from hoarder.stretch import browser_wav, ffmpeg_available, stretch_audio

REPO_ROOT = Path(__file__).resolve().parents[2]
HOST_DIR = Path(__file__).resolve().parent / "serum_host"
HOST_CACHE = serum_cache_dir()

AUDIO_MEDIA = {
    ".wav": "audio/wav",
    ".aif": "audio/aiff",
    ".aiff": "audio/aiff",
    ".flac": "audio/flac",
    ".mp3": "audio/mpeg",
    ".ogg": "audio/ogg",
    ".opus": "audio/ogg",
}


class GenerateRequest(BaseModel):
    bpm: int = 140
    key: str = "F minor"
    style: str = ""
    locked: dict[str, dict[str, Any]] = Field(default_factory=dict)
    serum_engines: dict[str, str] = Field(default_factory=dict)
    serum_types: dict[str, str] = Field(default_factory=dict)
    tracks: list[dict[str, Any]] | None = None
    filter_risers: bool = False
    filter_factory_serum: bool = False
    favorites_only: bool = False
    crate_id: int | None = None


class RerollRequest(BaseModel):
    slot: str
    current_path: str | None = None
    serum_engine: str = "both"
    serum_type: str = "any"
    filter_risers: bool = False
    filter_factory_serum: bool = False
    favorites_only: bool = False
    crate_id: int | None = None
    style: str = ""


class MidiNote(BaseModel):
    midi: int
    start_beat: float
    duration_beats: float
    velocity: int = 100


class SerumRenderRequest(BaseModel):
    role: str = "bass"
    bpm: float = 140
    bars: int = 4
    key: str = "F minor"
    octave: int = 2
    fxp: str | None = None
    notes: list[MidiNote] | None = None
    grid: list[dict[str, Any] | None] | None = None
    macros: list[float] | None = None


class SerumMacrosRequest(BaseModel):
    fxp: str


class SerumOpenRequest(BaseModel):
    fxp: str | None = None


class SaveLoopRequest(BaseModel):
    name: str
    bpm: int = 140
    bars: int | None = None
    key: str = "F minor"
    style: str = ""
    options: dict[str, Any] = Field(default_factory=dict)
    track_order: list[str] = Field(default_factory=list)
    slots: dict[str, Any] = Field(default_factory=dict)
    id: str | int | None = None
    crate_id: int | None = None
    progression: dict[str, Any] | None = None


class ExportTrack(BaseModel):
    id: str
    type: str = "track"
    path: str | None = None
    name: str | None = None
    kind: str | None = None
    midi: dict[str, Any] | None = None
    macros: list[float] | None = None


class ExportRequest(BaseModel):
    name: str | None = None
    bpm: float = 140
    key: str = "F minor"
    style: str = ""
    bars: int = 4
    tracks: list[ExportTrack] = Field(default_factory=list)
    open_folder: bool = False
    write_als: bool = False


class ExportOpenRequest(BaseModel):
    path: str | None = None


class ExportSelectRequest(BaseModel):
    paths: list[str] = Field(default_factory=list)
    folder: str | None = None


class ExportDragRequest(BaseModel):
    path: str


class HarmonyTrack(BaseModel):
    id: str
    type: str
    midi: dict[str, Any] | None = None
    octave: int | None = None
    density: float = 0.5
    variance: float = 0.5
    length: float = 0.5


class DiceChordsRequest(BaseModel):
    key: str = "F minor"
    style: str = ""
    avoid_recipe_id: str | None = None
    locked: bool = False
    tracks: list[HarmonyTrack] = Field(default_factory=list)
    density: float = 0.5
    variance: float = 0.5
    length: float = 0.5
    seed: int | None = None


class ApplyHarmonyRequest(BaseModel):
    key: str = "F minor"
    progression: dict[str, Any]
    tracks: list[HarmonyTrack] = Field(default_factory=list)


class SetChordsRequest(BaseModel):
    key: str = "F minor"
    progression: dict[str, Any]
    tracks: list[HarmonyTrack] = Field(default_factory=list)
    bar: int
    roman: str | None = None
    enabled: bool | None = None


class DiceLeadRequest(BaseModel):
    key: str = "F minor"
    style: str = ""
    progression: dict[str, Any]
    tracks: list[HarmonyTrack] = Field(default_factory=list)
    seed: int | None = None
    density: float = 0.5
    variance: float = 0.5
    length: float = 0.5


class DiceBassRequest(DiceLeadRequest):
    pass


class UserSettings(BaseModel):
    bpm: int = 140
    bars: int = 1
    key: str = "F minor"
    style: str = "Techno"
    filterRisers: bool = True
    filterFactorySerum: bool = False
    favoritesOnly: bool = False
    kidTime: bool = False
    serum1: bool = True
    serum2: bool = True
    instruments: dict[str, bool] = Field(default_factory=dict)
    theme: str = "dark"


def _no_console() -> dict[str, int]:
    if sys.platform != "win32":
        return {}
    return {"creationflags": subprocess.CREATE_NO_WINDOW}


def _find_py312() -> tuple[list[str], str] | None:
    if is_frozen():
        return [sys.executable], sys.executable
    if sys.version_info[:2] == (3, 12):
        return [sys.executable], sys.executable
    direct = Path.home() / "AppData/Local/Programs/Python/Python312/python.exe"
    if direct.is_file():
        return [str(direct)], str(direct)
    py = shutil.which("py")
    if py:
        return [py, "-3.12"], f"{py} -3.12"
    return None


def _host_subcommand(kind: str, extra: list[str] | None = None) -> tuple[list[str], str] | None:
    """Build subprocess argv + cwd for Serum host worker/render/editor in dev or frozen builds."""
    py_cmd = _find_py312()
    if not py_cmd:
        return None
    tail = list(extra or [])
    if is_frozen():
        flag = {
            "worker": "--internal-serum-worker",
            "render": "--internal-serum-render",
            "editor": "--internal-serum-editor",
        }[kind]
        cwd = data_root()
        cwd.mkdir(parents=True, exist_ok=True)
        return [*py_cmd[0], flag, *tail], str(cwd)
    script = {
        "worker": "cli_worker.py",
        "render": "cli_render.py",
        "editor": "cli_open_editor.py",
    }[kind]
    return [*py_cmd[0], str(HOST_DIR / script), *tail], str(REPO_ROOT)


class _SerumHostWorker:
    """Lazy long-lived Python 3.12 + DawDreamer subprocess worker."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._next_id = 1
        self._ready = False

    def kill(self) -> None:
        proc = self._proc
        self._proc = None
        self._ready = False
        if not proc:
            return
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
        except OSError:
            pass

    def _ensure(self) -> None:
        if self._proc is not None and self._proc.poll() is None and self._ready:
            return
        self.kill()
        launch = _host_subcommand("worker")
        if not launch:
            raise HTTPException(503, "Python 3.12 with dawdreamer is required for Serum rendering.")
        cmd, cwd = launch
        try:
            self._proc = subprocess.Popen(
                cmd,
                cwd=cwd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                **_no_console(),
            )
        except OSError as exc:
            raise HTTPException(500, f"failed to start Serum worker: {exc}") from exc

        assert self._proc.stdout is not None
        deadline = time.time() + 30
        while time.time() < deadline:
            if self._proc.poll() is not None:
                self.kill()
                raise HTTPException(500, "Serum worker failed to start")
            line = self._proc.stdout.readline()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(msg, dict) and msg.get("event") == "ready":
                self._ready = True
                return
        self.kill()
        raise HTTPException(504, "Serum worker ready timeout")

    def call(self, payload: dict[str, Any], *, timeout: float = 120) -> dict[str, Any]:
        with self._lock:
            last_err: Exception | None = None
            for _attempt in range(2):
                try:
                    self._ensure()
                    assert self._proc is not None and self._proc.stdin and self._proc.stdout
                    req_id = self._next_id
                    self._next_id += 1
                    body = {"action": "render", **payload, "id": req_id}
                    self._proc.stdin.write(json.dumps(body) + "\n")
                    self._proc.stdin.flush()
                    deadline = time.time() + timeout
                    while time.time() < deadline:
                        if self._proc.poll() is not None:
                            raise RuntimeError("Serum worker died mid-request")
                        line = self._proc.stdout.readline()
                        if not line:
                            time.sleep(0.01)
                            continue
                        try:
                            msg = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        if not isinstance(msg, dict):
                            continue
                        if msg.get("id") not in (None, req_id) and msg.get("event"):
                            continue
                        if msg.get("id") == req_id or (msg.get("id") is None and msg.get("ok") is not None):
                            msg.setdefault("id", req_id)
                            return msg
                    raise TimeoutError("Serum worker timed out")
                except Exception as exc:
                    last_err = exc
                    self.kill()
            raise HTTPException(500, f"Serum worker failed: {last_err}") from last_err


_HOST_WORKER = _SerumHostWorker()


def _parse_host_json(text: str) -> dict[str, Any] | None:
    raw = (text or "").strip()
    if not raw:
        return None
    try:
        val = json.loads(raw)
        if isinstance(val, dict):
            return val
    except json.JSONDecodeError:
        pass
    for line in reversed(raw.splitlines()):
        line = line.strip()
        brace = line.find("{")
        if brace < 0:
            continue
        try:
            val = json.loads(line[brace:])
            if isinstance(val, dict):
                return val
        except json.JSONDecodeError:
            continue
    return None


def _run_host_oneshot(payload: dict[str, Any], *, timeout: int = 120) -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        req_path = tmp_path / "req.json"
        res_path = tmp_path / "result.json"
        req_path.write_text(json.dumps({**payload, "result_path": str(res_path)}), encoding="utf-8")
        launch = _host_subcommand("render", ["--request", str(req_path)])
        if not launch:
            raise HTTPException(503, "Python 3.12 not found for Serum rendering.")
        cmd, cwd = launch
        proc = subprocess.run(
            cmd,
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
            **_no_console(),
        )
        result = None
        if res_path.is_file():
            try:
                result = json.loads(res_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                result = None
        if result is None:
            result = _parse_host_json(proc.stdout or "") or _parse_host_json(proc.stderr or "")
        if isinstance(result, dict):
            if result.get("ok"):
                return result
            raise HTTPException(500, result.get("error") or "host returned ok=false")
        raise HTTPException(500, f"Serum host failed (code {proc.returncode})")


def _run_host_cli(payload: dict[str, Any], *, timeout: int = 120) -> dict[str, Any]:
    def _fallback() -> dict[str, Any]:
        _HOST_WORKER.kill()
        time.sleep(0.2)
        return _run_host_oneshot(payload, timeout=timeout)

    try:
        result = _HOST_WORKER.call({"action": "render", **payload}, timeout=float(timeout))
        if result.get("ok"):
            return result
        err = str(result.get("error") or "host failed")
        if "not found" in err.lower() or "no notes" in err.lower():
            raise HTTPException(500, err)
        return _fallback()
    except HTTPException as exc:
        low = str(exc.detail or "").lower()
        if "not found" in low or "no notes" in low or "python 3.12" in low:
            raise
        return _fallback()
    except Exception:
        return _fallback()


def _export_dir(request: Request) -> Path:
    d = default_bounces_dir(request.app.state.db_path) / "reroll_exports"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _read_settings(db_path: Path) -> dict[str, Any]:
    defaults = UserSettings().model_dump()
    conn = connect(db_path)
    try:
        row = conn.execute("SELECT value FROM meta WHERE key = 'reroll_settings'").fetchone()
    finally:
        conn.close()
    if row is None:
        return defaults
    try:
        saved = json.loads(row["value"])
        if isinstance(saved, dict):
            defaults.update({k: saved[k] for k in defaults if k in saved})
    except json.JSONDecodeError:
        pass
    return defaults


def _write_settings(db_path: Path, data: dict[str, Any]) -> dict[str, Any]:
    cur = _read_settings(db_path)
    for k in cur:
        if k in data:
            cur[k] = data[k]
    cur["bpm"] = max(60, min(200, int(cur.get("bpm") or 140)))
    bars = int(cur.get("bars") or 1)
    cur["bars"] = 1 if bars <= 1 else (2 if bars == 2 else 4)
    conn = connect(db_path)
    try:
        conn.execute(
            "INSERT INTO meta (key, value) VALUES ('reroll_settings', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (json.dumps(cur),),
        )
        conn.commit()
    finally:
        conn.close()
    return cur


def _assert_fxp_allowed(request: Request, fxp: str) -> Path:
    fxp_path = Path(fxp)
    if not fxp_path.is_file():
        raise HTTPException(400, f"preset not found: {fxp}")
    if not is_serum_preset(fxp_path.suffix.lower(), str(fxp_path)):
        raise HTTPException(400, f"unsupported preset type: {fxp_path.suffix}")
    if is_under_root(fxp_path, request.app.state.roots):
        return fxp_path
    try:
        res = fxp_path.resolve()
        for d in DEFAULT_SERUM_DIRS:
            if d.exists() and (res == d.resolve() or d.resolve() in res.parents):
                return fxp_path
    except OSError:
        pass
    raise HTTPException(403, "preset path not in library")


def _open_folder(path: str) -> None:
    if sys.platform == "win32":
        os.startfile(path)  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path])


def create_reroll_router() -> APIRouter:
    router = APIRouter(prefix="/api/reroll", tags=["reroll"])

    @router.get("/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "warp": "ffmpeg-rubberband" if ffmpeg_available() else "web-audio",
        }

    @router.get("/library")
    def library_summary(request: Request) -> dict[str, Any]:
        cat = load_catalog_from_hoarder(request.app.state.db_path, request.app.state.roots)
        summary = cat.summary()
        summary["styles"] = catalog_style_suggestions(cat, limit=10)
        summary["roots"] = [
            {"id": r.id, "label": r.label, "path": str(r.path)}
            for r in request.app.state.roots
        ]
        return summary

    @router.post("/scan")
    def rescan(request: Request) -> dict[str, Any]:
        start_scan(request.app.state.db_path, request.app.state.roots)
        return library_summary(request)

    @router.get("/samples")
    def list_samples(
        request: Request,
        role: str | None = None,
        limit: int = Query(100, ge=1, le=500),
    ) -> dict[str, Any]:
        cat = load_catalog_from_hoarder(request.app.state.db_path, request.app.state.roots)
        items = cat.by_role(role, kind="sample") if role else cat.samples
        return {"count": len(items), "items": [a.to_dict() for a in items[:limit]]}

    @router.get("/audio")
    def stream_audio(request: Request, path: str = Query(...)):
        file_path = Path(unquote(path)).expanduser()
        if not is_under_root(file_path, request.app.state.roots):
            raise HTTPException(403, "path not in library")
        if not file_path.is_file():
            raise HTTPException(404, "file not found")
        ext = file_path.suffix.lower()
        if ext in {".aif", ".aiff", ".caf"}:
            wav = browser_wav(file_path)
            return Response(content=wav, media_type="audio/wav")
        media = AUDIO_MEDIA.get(ext) or mimetypes.guess_type(str(file_path))[0] or "application/octet-stream"
        return FileResponse(
            path=str(file_path),
            media_type=media,
            filename=file_path.name,
            headers={"Accept-Ranges": "bytes", "Cache-Control": "private, max-age=3600"},
        )

    @router.get("/warp")
    async def warp_audio(
        request: Request,
        path: str = Query(...),
        bpm: float = Query(..., ge=40.0, le=250.0),
        native_bpm: float | None = Query(None, ge=40.0, le=250.0),
        key: str = Query(""),
        semitones: float | None = Query(None, ge=-12.0, le=12.0),
        formant: bool = Query(False),
    ):
        """Pitch-preserving Rubber Band tempo & key warp (solves SAMPLE_WARP.md)."""
        file_path = Path(unquote(path)).expanduser()
        if not is_under_root(file_path, request.app.state.roots):
            raise HTTPException(403, "path not in library")
        if not file_path.is_file():
            raise HTTPException(404, "file not found")
        src_bpm = native_bpm or parse_bpm_from_name(file_path.name)
        tempo = 1.0
        if src_bpm and src_bpm > 0:
            tempo = float(bpm) / float(src_bpm)
            while tempo > 2.0:
                tempo *= 0.5
            while tempo < 0.5:
                tempo *= 2.0
        shift = float(semitones) if semitones is not None else 0.0
        if semitones is None and key:
            calc = transpose_semitones_from_name(file_path.name, key)
            if calc is not None:
                shift = float(max(-6, min(6, calc)))
        if abs(tempo - 1.0) < 0.005 and abs(shift) < 0.01:
            if file_path.suffix.lower() in {".aif", ".aiff", ".caf"}:
                return Response(content=await asyncio.to_thread(browser_wav, file_path), media_type="audio/wav")
            return FileResponse(path=str(file_path), media_type=AUDIO_MEDIA.get(file_path.suffix.lower(), "audio/wav"))
        try:
            wav = await asyncio.to_thread(
                stretch_audio,
                file_path,
                semitones=shift,
                tempo=tempo,
                formant=formant,
            )
        except ValueError as exc:
            raise HTTPException(415, str(exc)) from exc
        return Response(
            content=wav,
            media_type="audio/wav",
            headers={"Cache-Control": "private, max-age=3600"},
        )

    @router.post("/generate")
    def api_generate(request: Request, body: GenerateRequest) -> dict[str, Any]:
        cat = load_catalog_from_hoarder(
            request.app.state.db_path,
            request.app.state.roots,
            favorites_only=body.favorites_only,
            crate_id=body.crate_id,
        )
        if not cat.samples and not cat.serum:
            raise HTTPException(400, "Catalog is empty. Check roots and hit Rescan.")
        if body.tracks:
            result = generate_tracks(
                cat,
                body.tracks,
                bpm=body.bpm,
                key=body.key,
                style=body.style,
                filter_risers=bool(body.filter_risers),
                filter_factory_serum=bool(body.filter_factory_serum),
            )
            telemetry.track("hoarder_reroll", action="generate", track_count=len(body.tracks), style=body.style or None)
            return result
        result = generate_loop(
            cat,
            locked=body.locked,
            bpm=body.bpm,
            key=body.key,
            style=body.style,
            serum_engines=body.serum_engines or {},
            serum_types=body.serum_types or {},
            filter_risers=bool(body.filter_risers),
            filter_factory_serum=bool(body.filter_factory_serum),
        )
        telemetry.track("hoarder_reroll", action="generate", style=body.style or None)
        return result

    @router.post("/reroll")
    def api_reroll(request: Request, body: RerollRequest) -> dict[str, Any]:
        if not body.slot or not str(body.slot).strip():
            raise HTTPException(400, "slot required")
        cat = load_catalog_from_hoarder(
            request.app.state.db_path,
            request.app.state.roots,
            favorites_only=body.favorites_only,
            crate_id=body.crate_id,
        )
        result = reroll_slot(
            cat,
            body.slot,
            current_path=body.current_path,
            serum_engine=body.serum_engine or "both",
            serum_type=body.serum_type or "any",
            filter_risers=bool(body.filter_risers),
            filter_factory_serum=bool(body.filter_factory_serum),
            style=body.style or "",
        )
        telemetry.track("hoarder_reroll", action="reroll", style=body.style or None)
        return result

    def _harmony_track_dicts(tracks: list[HarmonyTrack]) -> list[dict[str, Any]]:
        if len(tracks) > 32:
            raise HTTPException(400, "too many tracks")
        return [t.model_dump() for t in tracks]

    @router.get("/harmony/recipes")
    def api_harmony_recipes() -> dict[str, Any]:
        return {
            "ok": True,
            "loop_bars": LOOP_BARS,
            "theme_romans": list(THEME_ROMANS),
            "recipes": [
                {
                    "id": rec["id"],
                    "label": rec["label"],
                    "romans": list(rec["romans"]),
                    "lanes": list(rec["lanes"]),
                    "pad_seventh": bool(rec["pad_seventh"]),
                }
                for rec in RECIPES.values()
            ],
        }

    @router.post("/harmony/dice-chords")
    def api_dice_chords(body: DiceChordsRequest) -> dict[str, Any]:
        if body.locked:
            raise HTTPException(409, "theme locked")
        try:
            res = dice_chords(
                key=body.key,
                style=body.style,
                tracks=_harmony_track_dicts(body.tracks),
                avoid_recipe_id=body.avoid_recipe_id,
                density=body.density,
                variance=body.variance,
                length=body.length,
                seed=body.seed,
            )
        except (ValueError, KeyError) as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"ok": True, **res}

    @router.post("/harmony/apply")
    def api_harmony_apply(body: ApplyHarmonyRequest) -> dict[str, Any]:
        try:
            res = apply_harmony(key=body.key, progression=body.progression, tracks=_harmony_track_dicts(body.tracks))
        except (ValueError, KeyError) as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"ok": True, **res}

    @router.post("/harmony/set-chords")
    def api_set_chords(body: SetChordsRequest) -> dict[str, Any]:
        try:
            res = apply_edited_harmony(
                key=body.key,
                progression=body.progression,
                tracks=_harmony_track_dicts(body.tracks),
                bar=body.bar,
                roman=body.roman,
                enabled=body.enabled,
            )
        except (ValueError, KeyError) as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"ok": True, **res}

    @router.post("/harmony/dice-bass")
    def api_dice_bass(body: DiceBassRequest) -> dict[str, Any]:
        try:
            res = dice_bass(
                key=body.key,
                progression=body.progression,
                tracks=_harmony_track_dicts(body.tracks),
                seed=body.seed,
                density=body.density,
                variance=body.variance,
                length=body.length,
            )
        except (ValueError, KeyError) as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"ok": True, **res}

    @router.post("/harmony/dice-lead")
    def api_dice_lead(body: DiceLeadRequest) -> dict[str, Any]:
        try:
            res = dice_lead(
                key=body.key,
                progression=body.progression,
                tracks=_harmony_track_dicts(body.tracks),
                seed=body.seed,
                density=body.density,
                variance=body.variance,
                length=body.length,
            )
        except (ValueError, KeyError) as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"ok": True, **res}

    @router.get("/serum/status")
    def serum_status() -> dict[str, Any]:
        from hoarder.reroll.serum_host.renderer import find_serum1_plugin, find_serum2_plugin

        py = _find_py312()
        s1 = find_serum1_plugin()
        s2 = find_serum2_plugin()
        has_s1 = s1 is not None
        has_s2 = s2 is not None
        return {
            "python312": py[1] if py else None,
            "serum_dll": has_s1,
            "serum2_vst3": has_s2,
            "ready": bool(py) and (has_s1 or has_s2),
            "serum1_ready": bool(py) and has_s1,
            "serum2_ready": bool(py) and has_s2,
            "editor": bool(py) and (has_s1 or has_s2),
        }

    @router.post("/serum/macros")
    def serum_macros(request: Request, body: SerumMacrosRequest) -> dict[str, Any]:
        fxp_path = str(_assert_fxp_allowed(request, body.fxp).resolve())
        result = _run_host_cli({"action": "macros", "fxp": fxp_path}, timeout=60)
        if not result.get("ok"):
            raise HTTPException(500, result.get("error", "macro inspect failed"))
        if fxp_path.lower().endswith(".serumpreset"):
            try:
                from hoarder.reroll.serum_host.renderer import apply_serum2_preset_macro_labels

                raw = result.get("all_macros") or result.get("macros") or []
                if isinstance(raw, list) and raw:
                    enriched = apply_serum2_preset_macro_labels(raw, fxp_path)
                    result = dict(result)
                    result["all_macros"] = enriched
                    result["macros"] = [m for m in enriched if m.get("mapped")]
                    result["mapped_count"] = len(result["macros"])
                    result["names_from_preset"] = True
            except Exception:
                pass
        return result

    @router.post("/serum/render")
    def serum_render(request: Request, body: SerumRenderRequest) -> dict[str, Any]:
        if body.fxp:
            _assert_fxp_allowed(request, body.fxp)
        payload: dict[str, Any] = {
            "bpm": body.bpm,
            "bars": body.bars,
            "key": body.key,
            "octave": body.octave,
            "fxp": body.fxp,
            "use_cache": True,
        }
        if body.macros is not None:
            payload["macros"] = [max(0.0, min(1.0, float(v))) for v in body.macros[:4]]
        if body.notes:
            payload["notes"] = [n.model_dump() for n in body.notes]
        elif body.grid is not None:
            payload["grid"] = body.grid
        else:
            raise HTTPException(400, "Provide notes or grid")
        result = _run_host_cli(payload, timeout=120)
        if not result.get("ok"):
            raise HTTPException(500, result.get("error", "render failed"))
        wav = result.get("wav")
        if not wav or not Path(wav).is_file():
            raise HTTPException(500, "render missing wav")
        result["url"] = f"/api/reroll/serum/audio?path={Path(wav).name}"
        result["role"] = body.role
        return result

    @router.post("/serum/open")
    def serum_open_editor(request: Request, body: SerumOpenRequest) -> dict[str, Any]:
        fxp = str(_assert_fxp_allowed(request, body.fxp).resolve()) if body.fxp else None
        extra = ["--fxp", fxp] if fxp else []
        launch = _host_subcommand("editor", extra)
        if not launch:
            raise HTTPException(503, "Python 3.12 not found")
        cmd, cwd = launch
        flags = 0
        if sys.platform == "win32":
            flags = getattr(subprocess, "DETACHED_PROCESS", 0x8) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200)
        proc = subprocess.Popen(
            cmd,
            cwd=cwd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            creationflags=flags,
            close_fds=True,
        )
        return {"ok": True, "pid": proc.pid, "fxp": fxp}

    @router.get("/serum/audio")
    def serum_audio(path: str = Query(...)):
        name = Path(path).name
        if name != path or ".." in name or "/" in name or "\\" in name:
            raise HTTPException(400, "invalid path")
        file_path = (HOST_CACHE / name).resolve()
        if not str(file_path).lower().startswith(str(HOST_CACHE.resolve()).lower()):
            raise HTTPException(403, "forbidden")
        if not file_path.is_file():
            raise HTTPException(404, "not found")
        return FileResponse(path=str(file_path), media_type="audio/wav", filename=name)

    @router.post("/export")
    def api_export(request: Request, body: ExportRequest) -> dict[str, Any]:
        if not body.tracks:
            raise HTTPException(400, "No tracks to export")

        def render_serum(payload: dict[str, Any]) -> dict[str, Any]:
            if payload.get("fxp"):
                try:
                    _assert_fxp_allowed(request, str(payload["fxp"]))
                except HTTPException as exc:
                    return {"ok": False, "error": str(exc.detail)}
            try:
                return _run_host_cli(payload, timeout=120)
            except Exception as exc:
                return {"ok": False, "error": str(exc)}

        export_root = _export_dir(request)
        manifest = export_loop(
            export_root=export_root,
            bpm=body.bpm,
            key=body.key,
            style=body.style,
            bars=body.bars,
            tracks=[t.model_dump() for t in body.tracks],
            name=body.name,
            render_serum=render_serum,
        )
        for f in manifest.get("files") or []:
            abs_path = f.get("abs_path")
            if abs_path:
                f["url"] = f"/api/reroll/export/file?path={quote(str(abs_path), safe='')}"
        if body.open_folder and manifest.get("folder"):
            try:
                _open_folder(str(manifest["folder"]))
            except OSError:
                pass
        telemetry.track("hoarder_export", source="reroll", track_count=len(body.tracks), bars=body.bars)
        return manifest

    def _allowed_export(request: Request, path: str | Path) -> Path:
        p = Path(path).expanduser().resolve()
        if not p.is_file():
            raise HTTPException(404, "file not found")
        allowed = [_export_dir(request).resolve()]
        ul = ableton_user_library_samples()
        if ul is not None:
            allowed.append((ul / "Reroll").resolve())
        if not any(str(p).lower().startswith(str(r).lower()) for r in allowed):
            raise HTTPException(403, "path not allowed")
        return p

    @router.get("/export/file")
    def export_serve_file(request: Request, path: str = Query(...)):
        file_path = _allowed_export(request, path)
        ext = file_path.suffix.lower()
        media = AUDIO_MEDIA.get(ext) or ("audio/midi" if ext in {".mid", ".midi"} else "application/octet-stream")
        return FileResponse(path=str(file_path), media_type=media, filename=file_path.name, content_disposition_type="attachment")

    @router.post("/export/open")
    def export_open_folder(request: Request, body: ExportOpenRequest) -> dict[str, Any]:
        root = _export_dir(request)
        target = Path(body.path).expanduser().resolve() if (body and body.path) else root
        if not str(target).lower().startswith(str(root.resolve()).lower()):
            raise HTTPException(403, "path must be under exports")
        if target.is_file():
            target = target.parent
        _open_folder(str(target))
        return {"ok": True, "path": str(target)}

    @router.post("/export/drag")
    async def export_drag_file(request: Request, body: ExportDragRequest) -> dict[str, Any]:
        if sys.platform != "win32":
            raise HTTPException(501, "native drag is only available on Windows")
        file_path = _allowed_export(request, body.path)
        effect = await asyncio.to_thread(drag_file, file_path)
        return {"ok": True, "path": str(file_path), "name": file_path.name, "effect": effect}

    @router.post("/export/select")
    def export_select_files(request: Request, body: ExportSelectRequest) -> dict[str, Any]:
        paths: list[Path] = []
        for raw in body.paths or []:
            try:
                paths.append(_allowed_export(request, raw))
            except HTTPException:
                continue
        if not paths and body.folder:
            folder = Path(body.folder).expanduser().resolve()
            root = _export_dir(request).resolve()
            if str(folder).lower().startswith(str(root).lower()) and folder.is_dir():
                paths = sorted(p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in {".wav", ".mid"})
        if not paths:
            raise HTTPException(400, "no selectable files")
        target = paths[0].parent
        if sys.platform == "win32":
            subprocess.Popen(f'explorer.exe /select,"{paths[0]}"')
        else:
            _open_folder(str(target))
        return {"ok": True, "selected": len(paths), "folder": str(target)}

    @router.get("/settings")
    def get_settings(request: Request) -> dict[str, Any]:
        return {"ok": True, "settings": _read_settings(request.app.state.db_path)}

    @router.put("/settings")
    @router.post("/settings")
    def save_settings(request: Request, body: UserSettings) -> dict[str, Any]:
        saved = _write_settings(request.app.state.db_path, body.model_dump())
        return {"ok": True, "settings": saved}

    # --- Unified Bundle <-> Reroll Session endpoints (also serves /loops for Reroll UI parity) ---

    @router.get("/bundles")
    @router.get("/loops")
    def list_bundles_as_loops(request: Request) -> dict[str, Any]:
        conn = connect(request.app.state.db_path)
        try:
            crates = list_crates(conn)
        finally:
            conn.close()
        items = []
        for c in crates:
            meta = c.get("session_meta") or {}
            items.append(
                {
                    "id": str(c["id"]),
                    "crate_id": c["id"],
                    "name": c["name"],
                    "count": c["count"],
                    "has_session": c["has_session"],
                    "bpm": meta.get("bpm"),
                    "key": meta.get("key"),
                    "style": meta.get("style"),
                    "bars": meta.get("bars"),
                    "saved_at": c.get("updated_at") or c.get("created_at"),
                    "track_count": meta.get("track_count") or c["count"],
                    "has_progression": bool(meta.get("has_progression")),
                }
            )
        return {"count": len(items), "items": items}

    @router.get("/bundles/{crate_id}")
    @router.get("/loops/{crate_id}")
    def load_bundle_session(crate_id: int, request: Request) -> dict[str, Any]:
        settings = _read_settings(request.app.state.db_path)
        conn = connect(request.app.state.db_path)
        try:
            doc = bundle_to_reroll_session(
                conn,
                crate_id,
                default_bpm=int(settings.get("bpm") or 140),
                default_key=str(settings.get("key") or "F minor"),
                default_style=str(settings.get("style") or "Techno"),
            )
        finally:
            conn.close()
        if doc is None:
            raise HTTPException(404, "bundle not found")
        doc["id"] = str(crate_id)
        return doc

    @router.post("/bundles")
    @router.post("/loops")
    def save_bundle_session(request: Request, body: SaveLoopRequest) -> dict[str, Any]:
        name = (body.name or "").strip()
        if not name:
            raise HTTPException(400, "name required")
        if not body.track_order:
            raise HTTPException(400, "no tracks to save")

        target_id: int | None = body.crate_id
        if target_id is None and body.id is not None:
            try:
                target_id = int(body.id)
            except (TypeError, ValueError):
                target_id = None

        stored_prog: dict[str, Any] | None = None
        if body.progression is not None:
            try:
                stored_prog = validate_progression(body.progression)
            except (ValueError, TypeError) as exc:
                raise HTTPException(400, str(exc)) from exc
        elif target_id is not None:
            conn = connect(request.app.state.db_path)
            try:
                prev = get_crate(conn, target_id)
            finally:
                conn.close()
            if prev and isinstance(prev.get("session"), dict) and isinstance(prev["session"].get("progression"), dict):
                stored_prog = reconcile_progression(prev["session"]["progression"], body.key)

        doc: dict[str, Any] = {
            "name": name,
            "bpm": int(body.bpm),
            "key": body.key,
            "style": body.style,
            "options": body.options or {},
            "track_order": list(body.track_order),
            "slots": body.slots or {},
            "version": 2,
        }
        if body.bars in (1, 2, 4):
            doc["bars"] = int(body.bars)
        if stored_prog is not None:
            doc["progression"] = stored_prog

        conn = connect(request.app.state.db_path)
        try:
            saved = save_reroll_session_to_bundle(conn, name=name, session=doc, crate_id=target_id)
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc
        finally:
            conn.close()
        return {
            "ok": True,
            "id": str(saved["id"]),
            "crate_id": saved["id"],
            "name": saved["name"],
            "bpm": doc["bpm"],
            "key": doc["key"],
            "style": doc["style"],
            "track_count": len(doc["track_order"]),
            "has_progression": stored_prog is not None,
        }

    @router.delete("/bundles/{crate_id}")
    @router.delete("/loops/{crate_id}")
    def delete_bundle_session(crate_id: int, request: Request) -> dict[str, Any]:
        conn = connect(request.app.state.db_path)
        try:
            ok = delete_crate(conn, crate_id)
        finally:
            conn.close()
        if not ok:
            raise HTTPException(404, "bundle not found")
        return {"ok": True, "id": str(crate_id)}

    @router.post("/from-sample/{sample_id}")
    def slot_from_sample(sample_id: int, request: Request) -> dict[str, Any]:
        """Build a locked Reroll track dict from one Hoarder sample/preset (for Browse -> Reroll)."""
        from hoarder.db import get_sample, row_dict

        conn = connect(request.app.state.db_path)
        try:
            row = get_sample(conn, sample_id)
        finally:
            conn.close()
        if row is None:
            raise HTTPException(404, "sample not in catalog")
        tid, slot = sample_to_reroll_slot(row_dict(row), set())
        return {"ok": True, "track_id": tid, "slot": slot}

    @router.post("/link-preview")
    async def reroll_link_preview(
        request: Request,
        file: UploadFile = File(...),
        bpm: float = Form(140.0),
        bars: int = Form(4),
    ) -> dict[str, Any]:
        """Push a mixed Reroll loop bounce to Hoarder Link so it plays synced to Live."""
        link = getattr(request.app.state, "link", None)
        if link is None:
            raise HTTPException(503, "link is not running")
        snap = link.snapshot()
        if not snap["connected"] or not snap["armed"]:
            raise HTTPException(409, "link is off")
        directory = Path(tempfile.gettempdir()) / "hoarder-link"
        directory.mkdir(parents=True, exist_ok=True)
        dest = directory / f"reroll_{uuid.uuid4().hex[:12]}.wav"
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

    return router
