"""Tests for cross-platform paths (Windows & macOS), frozen safety, auto-updater, and UI root management."""

from __future__ import annotations

import io
import urllib.error
import wave
from pathlib import Path

from fastapi.testclient import TestClient

from hoarder import __version__
from hoarder.app import create_app


def _write_wav(path: Path, seconds: float = 0.25) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "w") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(8000)
        handle.writeframes(b"\x00\x00" * int(8000 * seconds))


def test_paths_user_data_windows_and_macos(monkeypatch, tmp_path: Path) -> None:
    import hoarder.paths as paths_mod

    monkeypatch.delenv("HOARDER_DATA", raising=False)
    monkeypatch.setattr(paths_mod, "is_frozen", lambda: True)

    monkeypatch.setattr(paths_mod.sys, "platform", "win32")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "LocalAppData"))
    assert paths_mod.data_root() == tmp_path / "LocalAppData" / "Hoarder"

    monkeypatch.setattr(paths_mod.sys, "platform", "darwin")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "MacHome"))
    assert paths_mod.data_root() == tmp_path / "MacHome" / "Library" / "Application Support" / "Hoarder"

    monkeypatch.setenv("HOARDER_DATA", str(tmp_path / "CustomData"))
    assert paths_mod.data_root() == (tmp_path / "CustomData").resolve()


def test_rules_stamp_survives_frozen_pyz_modules(monkeypatch) -> None:
    import hoarder.db as db_mod

    monkeypatch.setattr(db_mod.role_rules, "__file__", "/nonexistent/pyz/hoarder/roles.pyc")
    stamp = db_mod._rules_stamp()
    assert isinstance(stamp, str) and len(stamp) == 40


def test_find_ffmpeg_prefers_bundled_binary(monkeypatch, tmp_path: Path) -> None:
    import hoarder.paths as paths_mod
    import hoarder.stretch as stretch_mod

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    exe_name = "ffmpeg.exe" if stretch_mod.sys.platform == "win32" else "ffmpeg"
    bundled = bin_dir / exe_name
    bundled.write_bytes(b"fake-ffmpeg")

    monkeypatch.setattr(paths_mod, "bundled_bin_dir", lambda: bin_dir)
    monkeypatch.setattr(stretch_mod.shutil, "which", lambda _name: "/usr/bin/ffmpeg")
    assert stretch_mod._find_ffmpeg() == str(bundled)


def test_reroll_host_subcommand_switches_for_frozen(monkeypatch, tmp_path: Path) -> None:
    import hoarder.reroll.router as rr

    monkeypatch.setattr(rr, "is_frozen", lambda: True)
    monkeypatch.setattr(rr, "data_root", lambda: tmp_path)
    cmd, cwd = rr._host_subcommand("worker")
    assert cmd == [rr.sys.executable, "--internal-serum-worker"]
    assert cwd == str(tmp_path)

    cmd2, _ = rr._host_subcommand("render", ["--request", "req.json"])
    assert cmd2 == [rr.sys.executable, "--internal-serum-render", "--request", "req.json"]


def test_updater_version_and_asset_selection() -> None:
    import hoarder.updater as upd

    assert upd.is_newer("v0.2.0", "0.1.0") is True
    assert upd.is_newer("0.1.0", "0.1.0") is False
    assert upd.is_newer("0.1.1", "0.1.0") is True
    assert upd.is_newer("0.0.9", "0.1.0") is False

    assets = [
        {"name": "Hoarder-Windows-x64.zip", "browser_download_url": "https://github.com/russell-merrick/hoarder/releases/download/v0.2.0/Hoarder-Windows-x64.zip"},
        {"name": "Hoarder-Setup.exe", "browser_download_url": "https://github.com/russell-merrick/hoarder/releases/download/v0.2.0/Hoarder-Setup.exe"},
        {"name": "Hoarder-macOS-AppleSilicon.zip", "browser_download_url": "https://github.com/russell-merrick/hoarder/releases/download/v0.2.0/Hoarder-macOS-AppleSilicon.zip"},
        {"name": "Hoarder-macOS-arm64.dmg", "browser_download_url": "https://github.com/russell-merrick/hoarder/releases/download/v0.2.0/Hoarder-macOS-arm64.dmg"},
    ]

    win_asset = upd.pick_release_asset(assets, platform="win32")
    assert win_asset is not None and win_asset["name"] == "Hoarder-Setup.exe"

    mac_asset = upd.pick_release_asset(assets, platform="darwin", machine="arm64")
    assert mac_asset is not None and mac_asset["name"] == "Hoarder-macOS-arm64.dmg"

    assert upd.pick_release_asset(assets, platform="linux") is None

    assert upd._is_trusted_download_url("https://github.com/russell-merrick/hoarder/releases/download/v0.2.0/Hoarder-Setup.exe")
    assert not upd._is_trusted_download_url("http://github.com/foo.exe")
    assert not upd._is_trusted_download_url("https://evil.example.com/Hoarder-Setup.exe")

    assert upd._can_auto_install_asset(win_asset["name"], win_asset["browser_download_url"], plat="win32", frozen=True)
    assert not upd._can_auto_install_asset(win_asset["name"], win_asset["browser_download_url"], plat="win32", frozen=False)
    assert upd._can_auto_install_asset(mac_asset["name"], mac_asset["browser_download_url"], plat="darwin", frozen=True)


def test_updater_check_handles_404_and_api_endpoints(monkeypatch, tmp_path: Path) -> None:
    import hoarder.updater as upd

    upd._cache["checked_at"] = 0.0
    upd._cache["data"] = None

    def raise_404():
        raise urllib.error.HTTPError(upd.LATEST_RELEASE_API, 404, "Not Found", {}, io.BytesIO(b""))

    monkeypatch.setattr(upd, "_fetch_latest_release", raise_404)
    res = upd.check_for_update(force=True)
    assert res["ok"] is True
    assert res["update_available"] is False
    assert res["current_version"] == __version__

    # Now simulate a newer release available
    monkeypatch.setattr(
        upd,
        "_fetch_latest_release",
        lambda: {
            "tag_name": "v9.9.9",
            "html_url": "https://github.com/russell-merrick/hoarder/releases/tag/v9.9.9",
            "body": "Big studio release",
            "assets": [
                {
                    "name": "Hoarder-Setup.exe",
                    "size": 123456,
                    "browser_download_url": "https://github.com/russell-merrick/hoarder/releases/download/v9.9.9/Hoarder-Setup.exe",
                },
                {
                    "name": "Hoarder-macOS-arm64.dmg",
                    "size": 234567,
                    "browser_download_url": "https://github.com/russell-merrick/hoarder/releases/download/v9.9.9/Hoarder-macOS-arm64.dmg",
                },
            ],
        },
    )

    app = create_app(
        db_path=tmp_path / "library.db",
        roots=[],
        roots_file=tmp_path / "roots.json",
        scan_on_start=False,
    )
    with TestClient(app) as client:
        st = client.get("/api/status")
        assert st.status_code == 200
        assert st.json()["version"] == __version__

        chk = client.get("/api/update/check?force=1")
        assert chk.status_code == 200
        body = chk.json()
        assert body["ok"] is True
        assert body["update_available"] is True
        assert body["latest_version"] == "9.9.9"
        # Not frozen in pytest -> falls back to release link rather than spawning installer
        assert body["can_auto_install"] is False

        applied = client.post("/api/update/apply")
        assert applied.status_code == 200
        app_body = applied.json()
        assert app_body["ok"] is True
        assert app_body["installing"] is False
        assert "v9.9.9" in app_body["release_url"]


def test_roots_api_add_and_remove(tmp_path: Path) -> None:
    sample_dir = tmp_path / "MySamples"
    _write_wav(sample_dir / "Kick_128bpm.wav")

    roots_file = tmp_path / "roots.json"
    app = create_app(
        db_path=tmp_path / "library.db",
        roots=[],
        roots_file=roots_file,
        scan_on_start=False,
    )
    with TestClient(app) as client:
        bad = client.post("/api/roots", json={"path": str(tmp_path / "DoesNotExist")})
        assert bad.status_code == 400

        added = client.post("/api/roots", json={"path": str(sample_dir), "label": "My Samples"})
        assert added.status_code == 200
        rid = added.json()["root"]["id"]
        assert roots_file.is_file()
        assert any(r["id"] == rid for r in added.json()["roots"])

        removed = client.delete(f"/api/roots/{rid}")
        assert removed.status_code == 200
        assert all(r["id"] != rid for r in removed.json()["roots"])

        missing = client.delete(f"/api/roots/{rid}")
        assert missing.status_code == 404


def test_telemetry_config_and_api(monkeypatch, tmp_path: Path) -> None:
    import hoarder.telemetry as tel

    monkeypatch.setenv("HOARDER_DATA", str(tmp_path))
    monkeypatch.delenv("HOARDER_NO_TELEMETRY", raising=False)
    monkeypatch.delenv("DO_NOT_TRACK", raising=False)

    # Under pytest, PYTEST_CURRENT_TEST disables sending by default
    assert tel.is_enabled() is False

    # When PYTEST_CURRENT_TEST is cleared, telemetry follows telemetry.json
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    assert tel.is_enabled() is True
    assert (tmp_path / "telemetry.json").is_file()

    sent: list[tuple[str, dict]] = []
    monkeypatch.setattr(tel, "_post_json", lambda url, payload: sent.append((url, payload)))

    class _SyncThread:
        def __init__(self, target, args=(), daemon=True):
            self._target = target
            self._args = args

        def start(self):
            self._target(*self._args)

    monkeypatch.setattr(tel.threading, "Thread", _SyncThread)

    tel.track("hoarder_launch", frozen=False)
    assert len(sent) == 1
    url, payload = sent[0]
    assert url.endswith("/capture/")
    assert payload["event"] == "hoarder_launch"
    assert payload["properties"]["app"] == "hoarder"
    assert payload["properties"]["version"] == __version__
    assert payload["properties"]["$process_person_profile"] is False

    # Opting out via API persists to telemetry.json and stops sending
    app = create_app(
        db_path=tmp_path / "library.db",
        roots=[],
        roots_file=tmp_path / "roots.json",
        scan_on_start=False,
    )
    with TestClient(app) as client:
        assert client.get("/api/telemetry").json() == {"enabled": True}
        assert client.post("/api/telemetry", json={"enabled": False}).json() == {"enabled": False}
        assert client.get("/api/telemetry").json() == {"enabled": False}

    tel.track("hoarder_launch", frozen=True)
    assert len(sent) == 1
