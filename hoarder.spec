# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller onedir bundle for Hoarder (Windows & macOS).

onedir avoids extracting ffmpeg and audio libraries into %TEMP% on every launch.
"""

import importlib.util
import platform
import sys
from pathlib import Path
from PyInstaller.utils.hooks import collect_all

try:
    ROOT = Path(SPECPATH)
except NameError:
    ROOT = Path.cwd()


def target_name() -> str:
    system = platform.system().lower()
    machine = platform.machine().lower()
    if system == "windows":
        return "windows-x64"
    if system == "darwin":
        return "darwin-arm64" if machine in {"arm64", "aarch64"} else "darwin-x64"
    raise SystemExit(f"Unsupported packaging target: {system}-{machine}")


TARGET = target_name()
bundle_root = ROOT / "bundle" / TARGET
bin_dir = bundle_root / "bin"
plugins_dir = bundle_root / "plugins"
if not bin_dir.is_dir():
    raise SystemExit(f"Missing {bin_dir}. Run: python scripts/bundle_deps.py --target {TARGET}")

datas = [
    (str(ROOT / "hoarder" / "static"), "hoarder/static"),
    (str(ROOT / "roots.example.json"), "."),
    (str(ROOT / "LICENSE"), "."),
    (str(bin_dir), "bin"),
]
if plugins_dir.is_dir() and any(plugins_dir.iterdir()):
    datas.append((str(plugins_dir), "plugins"))

binaries = []
hidden = [
    "uvicorn.logging",
    "uvicorn.loops",
    "uvicorn.loops.auto",
    "uvicorn.protocols",
    "uvicorn.protocols.http",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.websockets",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan",
    "uvicorn.lifespan.on",
    "websockets",
    "mutagen",
    "mido",
    "soundfile",
    "scipy.signal",
    "hoarder.app",
    "hoarder.reroll.serum_host.cli_worker",
    "hoarder.reroll.serum_host.cli_render",
    "hoarder.reroll.serum_host.cli_open_editor",
    "hoarder.reroll.serum_host.renderer",
]

# Collect native libraries and data for soundfile and optional Serum rendering packages.
for pkg in ("soundfile", "_soundfile_data", "dawdreamer", "serum2_preset_loader"):
    if importlib.util.find_spec(pkg) is not None:
        pkg_datas, pkg_bins, pkg_hidden = collect_all(pkg)
        datas.extend(pkg_datas)
        binaries.extend(pkg_bins)
        hidden.extend(pkg_hidden)

a = Analysis(
    [str(ROOT / "hoarder" / "__main__.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hidden,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "PIL.ImageTk"],
    noarchive=False,
)
pyz = PYZ(a.pure)

win_icon = ROOT / "hoarder" / "static" / "favicon.ico"
mac_icon = ROOT / "Hoarder.app" / "Contents" / "Resources" / "Hoarder.icns"

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Hoarder",
    icon=str(win_icon) if sys.platform == "win32" and win_icon.is_file() else None,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False if sys.platform == "win32" else True,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="Hoarder",
)
if sys.platform == "darwin":
    app = BUNDLE(
        coll,
        name="Hoarder.app",
        icon=str(mac_icon) if mac_icon.is_file() else None,
        bundle_identifier="com.russellmerrick.hoarder",
        info_plist={
            "CFBundleName": "Hoarder",
            "CFBundleDisplayName": "Hoarder",
            "NSHighResolutionCapable": True,
        },
    )
