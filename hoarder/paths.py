"""Path helpers for development checkouts and frozen desktop bundles (Windows & macOS)."""

from __future__ import annotations

import os
import platform
import sys
from pathlib import Path


def host_target() -> str:
    """Return the build target string ('windows-x64', 'darwin-arm64', or 'darwin-x64')."""
    system = platform.system().lower()
    machine = platform.machine().lower()
    if system == "windows":
        return "windows-x64"
    if system == "darwin":
        return "darwin-arm64" if machine in {"arm64", "aarch64"} else "darwin-x64"
    return f"{system}-{machine}"


def is_frozen() -> bool:
    """True when running inside a PyInstaller bundle."""
    return bool(getattr(sys, "frozen", False))


def install_root() -> Path:
    """Read-only bundle root: PyInstaller _MEIPASS when frozen, repo root in dev."""
    if is_frozen():
        return Path(getattr(sys, "_MEIPASS"))
    return Path(__file__).resolve().parents[1]


def user_data_root() -> Path:
    """Per-user writable data directory for Hoarder (survives app upgrades)."""
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA")
        if local:
            return Path(local) / "Hoarder"
        return Path.home() / "AppData" / "Local" / "Hoarder"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Hoarder"
    xdg = os.environ.get("XDG_DATA_HOME")
    if xdg:
        return Path(xdg) / "hoarder"
    return Path.home() / ".local" / "share" / "hoarder"


def data_root() -> Path:
    """Writable root for library.db, roots.json, bounces, caches, and logs.

    Set HOARDER_DATA to override. Frozen desktop builds always store user data
    in the OS user-data directory so upgrades never overwrite catalog/bundles
    and signed macOS .app bundles stay untouched. Source checkouts keep data
    in the repo root for seamless development.
    """
    override = os.environ.get("HOARDER_DATA")
    if override:
        return Path(override).expanduser().resolve()
    if is_frozen():
        return user_data_root()
    return install_root()


def static_dir() -> Path:
    """Locate Hoarder's static web assets in both dev and frozen builds."""
    candidate = install_root() / "hoarder" / "static"
    if candidate.is_dir():
        return candidate
    return Path(__file__).resolve().parent / "static"


def bundled_bin_dir() -> Path:
    """Folder holding bundled helper executables (e.g. ffmpeg)."""
    if is_frozen():
        return install_root() / "bin"
    staged = install_root() / "bundle" / host_target() / "bin"
    if staged.is_dir():
        return staged
    return install_root() / "bin"


def bundled_plugins_dir() -> Path:
    """Folder holding bundled DAW plugins (e.g. Hoarder Link) when packaged."""
    return install_root() / "plugins"


def default_db_path() -> Path:
    return data_root() / "library.db"


def default_roots_file() -> Path:
    return data_root() / "roots.json"


def serum_cache_dir() -> Path:
    """Writable cache for Serum offline render WAVs and state conversions."""
    folder = data_root() / "cache" / "serum"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def browser_profile_dir() -> Path:
    """Isolated Chromium profile dir for Hoarder's standalone app window."""
    if sys.platform == "win32":
        return user_data_root() / "browser-profile"
    if sys.platform == "darwin":
        return user_data_root() / "browser-profile"
    return user_data_root() / "browser-profile"


def log_file_path() -> Path:
    if sys.platform == "darwin":
        folder = Path.home() / "Library" / "Logs" / "Hoarder"
    else:
        folder = user_data_root()
    folder.mkdir(parents=True, exist_ok=True)
    return folder / "hoarder.log"
