"""Check GitHub Releases for newer versions of Hoarder and apply in-place updates (Windows & macOS)."""

from __future__ import annotations

import json
import os
import platform as _platform
import re
import shlex
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

from hoarder import __version__
from hoarder.paths import is_frozen

REPO = "russell-merrick/hoarder"
LATEST_RELEASE_API = f"https://api.github.com/repos/{REPO}/releases/latest"
RELEASES_PAGE = f"https://github.com/{REPO}/releases"
USER_AGENT = f"Hoarder/{__version__}"
_ALLOWED_DOWNLOAD_HOSTS = {
    "github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
}
_CACHE_TTL_S = 1800.0
_cache: dict = {"checked_at": 0.0, "data": None}


def parse_version(raw: str) -> tuple[int, ...]:
    """Parse 'v0.2.0' or '0.2.0-beta' into a comparable integer tuple."""
    cleaned = (raw or "").strip().lstrip("vV")
    nums = re.findall(r"\d+", cleaned.split("-", 1)[0])
    if not nums:
        return (0,)
    return tuple(int(n) for n in nums)


def is_newer(latest: str, current: str) -> bool:
    a = parse_version(latest)
    b = parse_version(current)
    width = max(len(a), len(b))
    a_pad = a + (0,) * (width - len(a))
    b_pad = b + (0,) * (width - len(b))
    return a_pad > b_pad


def _mac_arch_tag(machine: str | None = None) -> str:
    m = (machine or _platform.machine() or "").lower()
    return "arm64" if m in {"arm64", "aarch64"} else "x64"


def pick_release_asset(
    assets: list[dict],
    platform: str | None = None,
    *,
    machine: str | None = None,
) -> dict | None:
    """Pick the best installer asset for Windows or macOS."""
    plat = platform or sys.platform
    if plat == "win32":
        prefs = ("setup.exe", "windows-x64.zip", ".exe")
    elif plat == "darwin":
        arch = _mac_arch_tag(machine)
        prefs = (f"macos-{arch}.dmg", ".dmg", "macos", ".zip")
    else:
        return None

    for suffix in prefs:
        for asset in assets or []:
            name = str(asset.get("name") or "").lower()
            if suffix in name and asset.get("browser_download_url"):
                return asset
    return None


def _is_trusted_download_url(url: str) -> bool:
    parsed = urlparse(url)
    return parsed.scheme == "https" and (parsed.hostname or "").lower() in _ALLOWED_DOWNLOAD_HOSTS


def _can_auto_install_asset(
    asset_name: str | None,
    asset_url: str | None,
    *,
    plat: str | None = None,
    frozen: bool | None = None,
) -> bool:
    if not asset_name or not asset_url or not _is_trusted_download_url(asset_url):
        return False
    if not (is_frozen() if frozen is None else frozen):
        return False
    p = plat or sys.platform
    lower = asset_name.lower()
    if p == "win32":
        return lower.endswith(".exe")
    if p == "darwin":
        return lower.endswith(".dmg")
    return False


def _fetch_latest_release() -> dict:
    req = urllib.request.Request(
        LATEST_RELEASE_API,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/vnd.github+json",
        },
    )
    with urllib.request.urlopen(req, timeout=6) as resp:
        return json.load(resp)


def check_for_update(*, force: bool = False) -> dict:
    """Return update metadata from GitHub Releases. Never raises on network errors."""
    now = time.monotonic()
    if not force and _cache["data"] is not None and (now - _cache["checked_at"]) < _CACHE_TTL_S:
        return dict(_cache["data"])

    base = {
        "ok": True,
        "current_version": __version__,
        "latest_version": __version__,
        "update_available": False,
        "release_url": RELEASES_PAGE,
        "asset_name": None,
        "asset_url": None,
        "asset_size": 0,
        "can_auto_install": False,
        "notes": "",
        "error": None,
    }
    try:
        release = _fetch_latest_release()
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            # Repo has no published GitHub Release yet — treat cleanly as up to date.
            _cache["checked_at"] = now
            _cache["data"] = base
            return dict(base)
        base["ok"] = False
        base["error"] = f"HTTP {exc.code}"
        return base
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        base["ok"] = False
        base["error"] = str(exc)
        return base

    tag = str(release.get("tag_name") or "").strip()
    latest = tag.lstrip("vV") or __version__
    available = is_newer(latest, __version__)
    asset = pick_release_asset(release.get("assets") or [])
    asset_name = asset.get("name") if asset else None
    asset_url = asset.get("browser_download_url") if asset else None
    asset_size = int(asset.get("size") or 0) if asset else 0
    can_auto = bool(available and _can_auto_install_asset(asset_name, asset_url))

    result = {
        **base,
        "latest_version": latest,
        "update_available": available,
        "release_url": release.get("html_url") or RELEASES_PAGE,
        "asset_name": asset_name,
        "asset_url": asset_url,
        "asset_size": asset_size,
        "can_auto_install": can_auto,
        "notes": (release.get("body") or "").strip()[:1200],
    }
    _cache["checked_at"] = now
    _cache["data"] = result
    return dict(result)


def _macos_app_bundle_path() -> Path:
    """Locate the currently running Hoarder.app bundle on macOS, defaulting to /Applications/Hoarder.app."""
    try:
        cur = Path(sys.executable).resolve()
        for parent in cur.parents:
            if parent.suffix == ".app":
                return parent
    except OSError:
        pass
    return Path("/Applications/Hoarder.app")


def _launch_macos_updater_script(script: str) -> None:
    tmp = Path(tempfile.gettempdir()) / f"hoarder_update_{os.getpid()}.sh"
    tmp.write_text(
        "#!/bin/sh\nset -e\n" + script + f"\nrm -f {shlex.quote(str(tmp))}\n",
        encoding="utf-8",
        newline="\n",
    )
    os.chmod(tmp, 0o700)
    subprocess.Popen(
        ["/bin/sh", str(tmp)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def download_and_launch_installer(asset_url: str, asset_name: str) -> Path:
    """Download a verified GitHub Release asset and launch an in-place upgrade on Windows or macOS."""
    if not _is_trusted_download_url(asset_url):
        raise ValueError("Refusing to download update from an untrusted host.")
    safe_name = re.sub(r"[^A-Za-z0-9._\-]", "_", Path(asset_name).name)
    lower = safe_name.lower()
    if not lower.endswith((".exe", ".dmg")):
        raise ValueError(f"Unsupported installer format: {safe_name}")

    dest = Path(tempfile.gettempdir()) / safe_name
    part = dest.with_name(safe_name + ".part")
    req = urllib.request.Request(asset_url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=180) as resp, part.open("wb") as out:
        while True:
            chunk = resp.read(256 * 1024)
            if not chunk:
                break
            out.write(chunk)
    part.replace(dest)

    if sys.platform == "win32":
        if not lower.endswith(".exe"):
            raise ValueError("Auto-install on Windows requires a .exe installer.")
        subprocess.Popen(
            [
                str(dest),
                "/SILENT",
                "/SUPPRESSMSGBOXES",
                "/NORESTART",
            ],
            creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
        )
    elif sys.platform == "darwin":
        if not lower.endswith(".dmg"):
            raise ValueError("Auto-install on macOS requires a .dmg disk image.")
        app_dest = _macos_app_bundle_path()
        mnt = Path(tempfile.gettempdir()) / f"hoarder_mnt_{os.getpid()}"
        q_dmg = shlex.quote(str(dest))
        q_mnt = shlex.quote(str(mnt))
        q_app = shlex.quote(str(app_dest))
        script = (
            "sleep 1.2\n"
            f"mkdir -p {q_mnt}\n"
            f"hdiutil attach {q_dmg} -nobrowse -quiet -mountpoint {q_mnt}\n"
            f'if [ -d "{mnt}/Hoarder.app" ]; then\n'
            f"  rm -rf {q_app}\n"
            f'  ditto "{mnt}/Hoarder.app" {q_app}\n'
            "fi\n"
            f"hdiutil detach {q_mnt} -force -quiet || true\n"
            f"rmdir {q_mnt} 2>/dev/null || true\n"
            f"rm -f {q_dmg}\n"
            f"open {q_app}\n"
        )
        _launch_macos_updater_script(script)
    else:
        raise ValueError(f"Auto-install is supported on Windows and macOS only (got {sys.platform}).")
    return dest
