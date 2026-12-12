"""Desktop window launcher, stdio setup, and plugin sync for packaged Hoarder builds (Windows & macOS)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import urllib.request
import webbrowser
from pathlib import Path

from hoarder import __version__
from hoarder.paths import browser_profile_dir, bundled_plugins_dir, is_frozen, log_file_path, user_data_root

DEFAULT_PORT = 8770


def ensure_stdio() -> None:
    """Windowless PyInstaller builds on Windows set sys.stdout/stderr to None; uvicorn needs streams."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    stream = None
    try:
        stream = open(log_file_path(), "a", encoding="utf-8", errors="replace")
    except OSError:
        stream = open(os.devnull, "w", encoding="utf-8")
    if sys.stdout is None:
        sys.stdout = stream
    if sys.stderr is None:
        sys.stderr = stream


def is_server_alive(port: int = DEFAULT_PORT, timeout: float = 0.45) -> bool:
    url = f"http://127.0.0.1:{port}/api/status"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return resp.status == 200
    except Exception:
        return False


def _has_saved_window_placement(profile: Path) -> bool:
    prefs = profile / "Default" / "Preferences"
    if not prefs.is_file():
        return False
    try:
        return '"app_window_placement"' in prefs.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False


def open_app_window(url: str) -> None:
    """Open Hoarder as a standalone chromeless app window in Edge or Chrome, remembering window geometry."""
    profile = browser_profile_dir()
    profile.mkdir(parents=True, exist_ok=True)
    size_args = [] if _has_saved_window_placement(profile) else ["--window-size=1280,800"]

    if sys.platform == "win32":
        candidates = [
            Path(os.environ.get("ProgramFiles(x86)", "")) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
            Path(os.environ.get("ProgramFiles", "")) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
            Path(os.environ.get("ProgramFiles", "")) / "Google" / "Chrome" / "Application" / "chrome.exe",
            Path(os.environ.get("ProgramFiles(x86)", "")) / "Google" / "Chrome" / "Application" / "chrome.exe",
            Path(os.environ.get("LOCALAPPDATA", "")) / "Google" / "Chrome" / "Application" / "chrome.exe",
        ]
        exe: str | None = next((str(p) for p in candidates if p.is_file()), None)
        if not exe:
            exe = shutil.which("msedge") or shutil.which("chrome")
        if exe:
            args = [
                exe,
                f"--app={url}",
                f"--user-data-dir={profile}",
                "--disable-extensions",
                "--no-first-run",
                "--no-default-browser-check",
                *size_args,
            ]
            try:
                subprocess.Popen(
                    args,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "DETACHED_PROCESS", 0x00000008),
                )
                return
            except OSError:
                pass
    elif sys.platform == "darwin":
        candidates = [
            Path("/Applications/Microsoft Edge.app"),
            Path.home() / "Applications/Microsoft Edge.app",
            Path("/Applications/Google Chrome.app"),
            Path.home() / "Applications/Google Chrome.app",
        ]
        browser = next((str(p) for p in candidates if p.is_dir()), None)
        if browser:
            args = [
                "open",
                "-na",
                browser,
                "--args",
                f"--app={url}",
                f"--user-data-dir={profile}",
                "--disable-extensions",
                "--no-first-run",
                "--no-default-browser-check",
                *size_args,
            ]
            try:
                subprocess.Popen(
                    args,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
                return
            except OSError:
                pass

    webbrowser.open(url)


def sync_bundled_plugins_macos() -> None:
    """On macOS frozen builds, copy bundled Hoarder Link VST3/AU plugins into user Plug-Ins folders once per version."""
    if sys.platform != "darwin" or not is_frozen():
        return
    src_root = bundled_plugins_dir()
    if not src_root.is_dir():
        return
    stamp_file = user_data_root() / "plugins-synced-version.txt"
    if stamp_file.is_file():
        try:
            if stamp_file.read_text(encoding="utf-8").strip() == __version__:
                return
        except OSError:
            pass

    targets = (
        ("Hoarder Link.vst3", Path.home() / "Library" / "Audio" / "Plug-Ins" / "VST3" / "Hoarder Link.vst3"),
        ("Hoarder Link.component", Path.home() / "Library" / "Audio" / "Plug-Ins" / "Components" / "Hoarder Link.component"),
    )
    copied_any = False
    for name, dest in targets:
        src = src_root / name
        if not src.exists():
            continue
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.exists():
                shutil.rmtree(dest)
            shutil.copytree(src, dest, symlinks=True)
            copied_any = True
        except OSError:
            pass

    if copied_any:
        try:
            stamp_file.parent.mkdir(parents=True, exist_ok=True)
            stamp_file.write_text(__version__, encoding="utf-8")
        except OSError:
            pass


def pick_folder_dialog(prompt: str = "Choose a sample or preset folder for Hoarder") -> str | None:
    """Open a native OS folder picker on Windows or macOS. Returns chosen path or None if cancelled."""
    if sys.platform == "win32":
        ps_script = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "$dlg = New-Object System.Windows.Forms.FolderBrowserDialog; "
            f"$dlg.Description = '{prompt.replace(chr(39), chr(39)*2)}'; "
            "$dlg.UseDescriptionForTitle = $true; "
            "$top = New-Object System.Windows.Forms.Form; "
            "$top.TopMost = $true; "
            "if ($dlg.ShowDialog($top) -eq [System.Windows.Forms.DialogResult]::OK) { "
            "Write-Output $dlg.SelectedPath }"
        )
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-STA", "-Command", ps_script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
            check=False,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        chosen = (proc.stdout or "").strip()
        return chosen or None

    if sys.platform == "darwin":
        osa = f'POSIX path of (choose folder with prompt "{prompt.replace(chr(34), "")}")'
        proc = subprocess.run(
            ["osascript", "-e", osa],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
            check=False,
        )
        if proc.returncode != 0:
            return None
        chosen = (proc.stdout or "").strip().rstrip("/")
        return chosen or None

    return None
