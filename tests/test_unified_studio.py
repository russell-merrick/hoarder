"""End-to-end tests for the unified Hoarder + Reroll + Resampler studio."""

from __future__ import annotations

import io
import math
import wave
from pathlib import Path

import numpy as np
from fastapi.testclient import TestClient

from hoarder.app import create_app
from hoarder.resample.analyze import detect_notes
from hoarder.roots import Root
from hoarder.scan import _run


def _write_tone_wav(
    path: Path,
    notes_hz: list[tuple[float, float]],
    *,
    sr: int = 22050,
    amp: float = 0.6,
) -> None:
    """Write a mono 16-bit WAV with sequential sine tones [(hz, dur_sec), ...]."""
    path.parent.mkdir(parents=True, exist_ok=True)
    chunks: list[np.ndarray] = []
    for hz, dur in notes_hz:
        n = max(1, int(round(sr * dur)))
        t = np.arange(n, dtype=np.float32) / float(sr)
        if hz <= 0:
            chunks.append(np.zeros(n, dtype=np.float32))
        else:
            env = np.ones(n, dtype=np.float32)
            fade = min(int(sr * 0.01), n // 4)
            if fade > 0:
                env[:fade] = np.linspace(0.0, 1.0, fade)
                env[-fade:] = np.linspace(1.0, 0.0, fade)
            sig = (amp * np.sin(2.0 * math.pi * hz * t) * env).astype(np.float32)
            chunks.append(sig)
    full = np.concatenate(chunks) if chunks else np.zeros(sr // 2, dtype=np.float32)
    pcm = (np.clip(full, -1.0, 1.0) * 32767.0).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())


def _build_fixture_app(tmp_path: Path):
    samples_dir = tmp_path / "samples"
    serum_dir = tmp_path / "serum"
    bounces_dir = tmp_path / "bounces"
    bounces_dir.mkdir(parents=True, exist_ok=True)

    # Create representative audio + Serum library
    _write_tone_wav(samples_dir / "TechnoPack" / "Kicks" / "TH_Kick_01.wav", [(65.0, 0.35)])
    _write_tone_wav(samples_dir / "TechnoPack" / "Hats" / "TH_Hat_Closed_01.wav", [(900.0, 0.25)])
    _write_tone_wav(
        samples_dir / "TechnoPack" / "Vocals" / "VOX_128bpm_Hook_Am.wav",
        [(440.0, 0.45), (523.25, 0.45), (659.25, 0.45), (440.0, 0.45)],
    )
    _write_tone_wav(
        samples_dir / "HousePack" / "Synth Loops" / "HP_120bpm_Synth_Loop_Fm.wav",
        [(349.23, 0.6), (415.30, 0.6), (523.25, 0.6)],
    )
    _write_tone_wav(
        samples_dir / "TechnoPack" / "FX" / "TH_Riser_Sweep.wav",
        [(300.0, 0.8)],
    )

    # Serum 1 (.fxp) and Serum 2 (.SerumPreset) files
    s1_bass = serum_dir / "User" / "Bass" / "Sub_Acid.fxp"
    s1_bass.parent.mkdir(parents=True, exist_ok=True)
    s1_bass.write_bytes(b"CcnK" + b"\x00" * 64)

    s2_lead = serum_dir / "Splice" / "Leads" / "Warehouse_Lead.SerumPreset"
    s2_lead.parent.mkdir(parents=True, exist_ok=True)
    s2_lead.write_bytes(b"SERUM2" + b"\x00" * 64)

    s2_factory = serum_dir / "Factory" / "Bass" / "Stock_Sub.SerumPreset"
    s2_factory.parent.mkdir(parents=True, exist_ok=True)
    s2_factory.write_bytes(b"SERUM2" + b"\x00" * 64)

    db_path = tmp_path / "library.db"
    roots = (
        Root("curated", "Samples", samples_dir),
        Root("serum2", "Serum", serum_dir),
        Root("bounces", "Bounces", bounces_dir),
    )
    _run(db_path, roots)
    app = create_app(db_path, roots, scan_on_start=False)
    return app, db_path, samples_dir, serum_dir


def test_serum_presets_indexed_with_category_and_origin(tmp_path: Path) -> None:
    app, _, _, _ = _build_fixture_app(tmp_path)
    with TestClient(app) as client:
        res = client.get("/api/samples", params={"kind": "serum"})
        assert res.status_code == 200
        items = res.json()["items"]
        assert len(items) == 3
        by_name = {i["name"]: i for i in items}
        assert by_name["Sub_Acid.fxp"]["is_serum"] is True
        assert by_name["Sub_Acid.fxp"]["preset_category"] == "bass"
        assert by_name["Sub_Acid.fxp"]["preset_origin"] == "user"
        assert "bass" in by_name["Sub_Acid.fxp"]["roles"]
        assert by_name["Warehouse_Lead.SerumPreset"]["preset_category"] == "lead"
        assert by_name["Warehouse_Lead.SerumPreset"]["preset_origin"] == "splice"
        assert by_name["Stock_Sub.SerumPreset"]["preset_origin"] == "factory"


def test_yin_note_detection_finds_sung_melody() -> None:
    sr = 22050
    notes_hz = [(440.0, 0.35), (523.25, 0.35), (659.25, 0.35)]  # A4, C5, E5
    parts = []
    for hz, dur in notes_hz:
        t = np.arange(int(sr * dur), dtype=np.float32) / float(sr)
        parts.append((0.6 * np.sin(2.0 * math.pi * hz * t)).astype(np.float32))
    mono = np.concatenate(parts)
    result = detect_notes(mono, sr)
    pcs = [n["pc"] for n in result["notes"]]
    assert "A" in pcs
    assert "C" in pcs
    assert "E" in pcs
    assert len(result["notes"]) >= 3


def test_resample_catalog_open_pitch_bounce_bundle_and_kits(tmp_path: Path) -> None:
    app, _, _, _ = _build_fixture_app(tmp_path)
    with TestClient(app) as client:
        # 1) Catalog excludes kicks/hats/risers by default and keeps vocals/synths
        cat = client.get("/api/resample/catalog", params={"kind": "all"}).json()
        names = {h["name"] for h in cat["hits"]}
        assert "VOX_128bpm_Hook_Am.wav" in names
        assert "HP_120bpm_Synth_Loop_Fm.wav" in names
        assert "TH_Kick_01.wav" not in names
        assert "TH_Riser_Sweep.wav" not in names

        vox = next(h for h in cat["hits"] if h["name"] == "VOX_128bpm_Hook_Am.wav")

        # 2) Open sample -> detects key Am, BPM 128, and notes A/C/E
        opened = client.post(f"/api/resample/open/{vox['id']}")
        assert opened.status_code == 200
        payload = opened.json()
        assert payload["key_root"] == "A"
        assert payload["key_mode"] == "minor"
        assert payload["estimated_bpm"] == 128.0
        assert len(payload["notes"]) >= 3

        # 3) Real formant-preserved pitched source returns a valid WAV
        pitched = client.get(payload["source_url"], params={"semitones": 2, "formant": True})
        assert pitched.status_code == 200
        assert pitched.content.startswith(b"RIFF")

        # 4) Bounce saves into bounces/, indexes in library.db, and attaches to Bundle
        crate = client.post("/api/crates", json={"name": "Vocal Ideas"}).json()
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(22050)
            wf.writeframes(b"\x00\x00" * 4410)
        bounced = client.post(
            "/api/resample/bounce",
            data={
                "filename": "chopped_hook.wav",
                "bpm": "128",
                "key_root": "A",
                "key_mode": "minor",
                "crate_id": str(crate["id"]),
            },
            files={"file": ("chopped_hook.wav", buf.getvalue(), "audio/wav")},
        )
        assert bounced.status_code == 200
        bdata = bounced.json()
        assert bdata["ok"] is True
        assert bdata["added_to_crate"] is True
        assert Path(bdata["path"]).is_file()

        crate_items = client.get(f"/api/crates/{crate['id']}/items").json()["items"]
        assert any(i["id"] == bdata["id"] for i in crate_items)

        # 5) Kits persist in SQLite
        saved_kit = client.post("/api/resample/kits", json={"name": "UKG Lock", "data": {"bpm": 134}})
        assert saved_kit.status_code == 200
        kits = client.get("/api/resample/kits").json()["kits"]
        assert any(k["name"] == "UKG Lock" and k["data"]["bpm"] == 134 for k in kits)
        assert client.delete("/api/resample/kits/UKG%20Lock").status_code == 200


def test_reroll_catalog_bundle_unification_warp_and_export(tmp_path: Path) -> None:
    app, _, samples_dir, _ = _build_fixture_app(tmp_path)
    with TestClient(app) as client:
        # 1) Reroll library reads straight from Hoarder's DB
        lib = client.get("/api/reroll/library").json()
        assert lib["sample_count"] == 5
        assert lib["serum_count"] == 3
        assert lib["serum1_count"] == 1
        assert lib["serum2_count"] == 2
        assert lib["serum_factory_count"] == 1

        # 2) Generate honors filter_factory_serum & filter_risers
        gen = client.post(
            "/api/reroll/generate",
            json={
                "bpm": 140,
                "key": "F minor",
                "style": "Techno",
                "filter_risers": True,
                "filter_factory_serum": True,
                "tracks": [
                    {"id": "kick", "type": "kick"},
                    {"id": "bass", "type": "bass", "serum_engine": "both", "serum_type": "bass"},
                    {"id": "fx", "type": "fx"},
                ],
            },
        )
        assert gen.status_code == 200
        slots = gen.json()["slots"]
        assert "TH_Kick_01.wav" in slots["kick"]["path"]
        assert "Stock_Sub.SerumPreset" not in (slots["bass"].get("path") or "")
        assert slots["fx"]["empty"] is True  # riser filtered out!

        # 3) Bundle <-> Reroll unification
        all_items = client.get("/api/samples", params={"limit": 100}).json()["items"]
        kick = next(i for i in all_items if i["name"] == "TH_Kick_01.wav")
        vox = next(i for i in all_items if i["name"] == "VOX_128bpm_Hook_Am.wav")
        hat = next(i for i in all_items if i["name"] == "TH_Hat_Closed_01.wav")
        bass_preset = next(i for i in all_items if i["name"] == "Sub_Acid.fxp")

        crate = client.post("/api/crates", json={"name": "Warehouse Idea"}).json()
        cid = crate["id"]
        for item in (kick, vox, bass_preset):
            assert client.post(f"/api/crates/{cid}/items", json={"sample_id": item["id"]}).status_code == 200

        # Open Bundle in Reroll -> all 3 items become locked tracks
        loaded = client.get(f"/api/reroll/bundles/{cid}")
        assert loaded.status_code == 200
        doc = loaded.json()
        assert set(doc["track_order"]) == {"kick", "vocal", "bass"}
        assert doc["slots"]["kick"]["locked"] is True
        assert doc["slots"]["bass"]["kind"] == "serum"
        assert doc["slots"]["vocal"]["path"] == vox["path"]

        # Save Reroll session (with chords) back onto that Bundle
        chords = client.post(
            "/api/reroll/harmony/dice-chords",
            json={"key": "F minor", "style": "Techno", "tracks": [{"id": "bass", "type": "bass"}]},
        ).json()
        saved = client.post(
            "/api/reroll/loops",
            json={
                "name": "Warehouse Idea",
                "crate_id": cid,
                "bpm": 140,
                "bars": 4,
                "key": "F minor",
                "style": "Techno",
                "track_order": doc["track_order"],
                "slots": doc["slots"],
                "progression": chords["progression"],
            },
        )
        assert saved.status_code == 200
        assert saved.json()["has_progression"] is True

        # Browse sees has_session=True on the Bundle
        crates_now = client.get("/api/crates").json()["crates"]
        wh = next(c for c in crates_now if c["id"] == cid)
        assert wh["has_session"] is True
        assert wh["session_meta"]["bpm"] == 140

        # Add a new hat in Browse -> reopening Bundle in Reroll keeps chords AND merges the new hat!
        assert client.post(f"/api/crates/{cid}/items", json={"sample_id": hat["id"]}).status_code == 200
        reloaded = client.get(f"/api/reroll/bundles/{cid}").json()
        assert reloaded["progression"] is not None
        assert "hats" in reloaded["track_order"]
        assert reloaded["slots"]["hats"]["locked"] is True

        # 4) Pitch-preserving Rubber Band warp endpoint (solves SAMPLE_WARP.md)
        synth_path = samples_dir / "HousePack" / "Synth Loops" / "HP_120bpm_Synth_Loop_Fm.wav"
        warped = client.get(
            "/api/reroll/warp",
            params={"path": str(synth_path), "bpm": 140, "key": "G minor"},
        )
        assert warped.status_code == 200
        assert warped.content.startswith(b"RIFF")

        # 5) Export stems + MIDI
        exported = client.post(
            "/api/reroll/export",
            json={
                "name": "warehouse",
                "bpm": 140,
                "key": "F minor",
                "style": "Techno",
                "bars": 1,
                "tracks": [
                    {"id": "kick", "type": "kick", "path": kick["path"], "name": kick["name"]},
                    {
                        "id": "lead_audio",
                        "type": "lead_audio",
                        "path": str(synth_path),
                        "name": synth_path.name,
                    },
                ],
            },
        )
        assert exported.status_code == 200
        ex = exported.json()
        assert len(ex["audio"]) == 2
        assert all(Path(f["abs_path"]).is_file() for f in ex["audio"])


def test_unified_views_and_static_assets_serve(tmp_path: Path) -> None:
    app, _, _, _ = _build_fixture_app(tmp_path)
    with TestClient(app) as client:
        for url in (
            "/",
            "/views/reroll",
            "/views/resample",
            "/static/app.js",
            "/static/styles.css",
            "/static/resample/app.js",
            "/static/resample/live.js",
            "/static/resample/viz.js",
            "/static/reroll/app.js",
            "/static/reroll/midi.js",
            "/static/reroll/harmony.js",
        ):
            r = client.get(url)
            assert r.status_code == 200, f"failed to serve {url}: {r.status_code}"


def test_headless_browser_switches_tabs_and_hands_off_samples(tmp_path: Path) -> None:
    """Drive the real unified UI in headless Edge across Browse, Reroll, and Resample."""
    import subprocess
    import threading
    import time

    import uvicorn

    from tests.test_link_page import _Attached, _QuietServer, _edge, _free_port

    app, _, _, _ = _build_fixture_app(tmp_path)
    port = _free_port()
    server = _QuietServer(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    profile = tmp_path / "edge"
    profile.mkdir()
    debug_port = _free_port()
    page = None
    try:
        deadline = time.time() + 10
        while time.time() < deadline and not server.started:
            time.sleep(0.05)
        edge = _edge()
        proc = subprocess.Popen(
            [
                str(edge),
                "--headless=new",
                f"--remote-debugging-port={debug_port}",
                f"--user-data-dir={profile}",
                f"http://127.0.0.1:{port}/",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        page = _Attached(debug_port, proc)
        page.open(f"http://127.0.0.1:{port}/")

        # 1) Browse loads and displays samples + unified tabs
        assert page.wait(
            "(() => document.querySelectorAll('#studio-tabs .studio-tab').length === 3"
            " && document.querySelectorAll('#hits .hit').length >= 5)()"
        )

        # 2) Switch to Resample tab with no Browse sample selected -> duplicate browser is hidden, clean empty state shown
        page.eval("document.querySelector('#studio-tabs [data-tab=\"resample\"]').click()")
        assert page.wait(
            "(() => {"
            " const f = document.querySelector('#frame-resample');"
            " const doc = f && f.contentDocument;"
            " if (!doc) return false;"
            " const hdr = doc.querySelector('header.top');"
            " const lib = doc.querySelector('#library');"
            " const empty = doc.querySelector('#embed-empty');"
            " if (!hdr || !lib || !empty) return false;"
            " return getComputedStyle(hdr).display === 'none'"
            "  && getComputedStyle(lib).display === 'none'"
            "  && getComputedStyle(empty).display !== 'none';"
            "})()",
            seconds=15.0,
        )

        # 3) Switch back to Browse, pick vocal sample, click '✂️ Resample' -> opens workspace & detects notes
        page.eval("document.querySelector('#studio-tabs [data-tab=\"browse\"]').click()")
        page.eval(
            "(() => {"
            " const row = [...document.querySelectorAll('#hits .hit')].find(r => r.textContent.includes('VOX_128bpm'));"
            " row.click();"
            " document.querySelector('#now-resample').click();"
            "})()"
        )
        assert page.wait(
            "(() => {"
            " const doc = document.querySelector('#frame-resample').contentDocument;"
            " const ws = doc && doc.querySelector('#workspace');"
            " const empty = doc && doc.querySelector('#embed-empty');"
            " const status = doc && doc.querySelector('#status')?.textContent || '';"
            " return ws && !ws.classList.contains('hidden')"
            "  && empty && empty.classList.contains('hidden')"
            "  && status.includes('found');"
            "})()",
            seconds=15.0,
        )

        # 4) Switch to Reroll tab -> iframe boots, reads Hoarder catalog, populates slots
        page.eval("document.querySelector('#studio-tabs [data-tab=\"reroll\"]').click()")
        assert page.wait(
            "(() => {"
            " const f = document.querySelector('#frame-reroll');"
            " const doc = f && f.contentDocument;"
            " if (!doc) return false;"
            " const hdr = doc.querySelector('header.topbar');"
            " if (!hdr) return false;"
            " const topHidden = getComputedStyle(hdr).display === 'none';"
            " const slots = doc.querySelectorAll('#slot-list .slot');"
            " const status = doc.querySelector('#status')?.textContent || '';"
            " return topHidden && slots.length >= 1 && status.includes('Rerolled');"
            "})()",
            seconds=15.0,
        )

        # 5) Create a Bundle via API, add kick + vocal, and open it in Reroll via HoarderStudio!
        page.eval(
            "(async () => {"
            " const samples = (await fetch('/api/samples?limit=50').then(r => r.json())).items;"
            " const kick = samples.find(s => s.name.includes('Kick'));"
            " const vox = samples.find(s => s.name.includes('VOX_128bpm'));"
            " const c = await fetch('/api/crates', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({name:'Live Test Bundle'})}).then(r => r.json());"
            " await fetch(`/api/crates/${c.id}/items`, {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({sample_id: kick.id})});"
            " await fetch(`/api/crates/${c.id}/items`, {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({sample_id: vox.id})});"
            " window.HoarderStudio.openBundleInReroll(c.id);"
            "})()"
        )
        assert page.wait(
            "(() => {"
            " const doc = document.querySelector('#frame-reroll').contentDocument;"
            " const names = [...doc.querySelectorAll('#slot-list .slot-name')].map(el => el.textContent);"
            " return names.some(n => n.includes('TH_Kick_01')) && names.some(n => n.includes('VOX_128bpm'));"
            "})()",
            seconds=15.0,
        )
    finally:
        if page is not None:
            page.close()
        server.should_exit = True
        thread.join(timeout=5)

