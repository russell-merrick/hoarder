"""Lightweight, anonymous, opt-out PostHog telemetry for Hoarder.

Sends only high-level counts (hoarder_launch, hoarder_scan, hoarder_reroll,
hoarder_resample_bounce, hoarder_export, hoarder_update_apply) with a random
local install UUID, app version, OS, and arch. Never sends sample names,
filenames, folder paths, or personal data.
"""

from __future__ import annotations

import json
import os
import platform
import sys
import threading
import urllib.request
import uuid
from pathlib import Path
from typing import Any

from hoarder import __version__
from hoarder.paths import data_root

# Public write-only PostHog project API key (phc_...) and capture endpoint.
DEFAULT_POSTHOG_KEY = "phc_xNsas7pg4iZkjpNuG7Jyu36Sc5q6tsYHhu4RwsHirxRN"
DEFAULT_POSTHOG_HOST = "https://us.i.posthog.com"
_TIMEOUT_S = 2.0


def _config_path() -> Path:
    return data_root() / "telemetry.json"


def _load_config() -> dict:
    path = _config_path()
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("install_id"):
                return {
                    "install_id": str(data["install_id"]),
                    "enabled": bool(data.get("enabled", True)),
                }
        except Exception:
            pass
    cfg = {"install_id": str(uuid.uuid4()), "enabled": True}
    _save_config(cfg)
    return cfg


def _save_config(cfg: dict) -> None:
    try:
        path = _config_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    except Exception:
        pass


def posthog_key() -> str:
    return (os.environ.get("HOARDR_POSTHOG_KEY") or os.environ.get("HOARDER_POSTHOG_KEY") or DEFAULT_POSTHOG_KEY).strip()


def capture_url() -> str:
    host = (
        os.environ.get("HOARDR_POSTHOG_HOST")
        or os.environ.get("HOARDER_POSTHOG_HOST")
        or DEFAULT_POSTHOG_HOST
    ).strip().rstrip("/")
    return f"{host}/capture/"


def _env_disabled() -> bool:
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return True
    if os.environ.get("HOARDR_NO_TELEMETRY", "").strip().lower() in {"1", "true", "yes"}:
        return True
    if os.environ.get("HOARDER_NO_TELEMETRY", "").strip().lower() in {"1", "true", "yes"}:
        return True
    if os.environ.get("DO_NOT_TRACK", "").strip().lower() in {"1", "true", "yes"}:
        return True
    return False


def is_enabled() -> bool:
    if _env_disabled():
        return False
    return bool(_load_config().get("enabled", True))


def set_enabled(enabled: bool) -> dict:
    cfg = _load_config()
    cfg["enabled"] = bool(enabled)
    _save_config(cfg)
    return {"enabled": cfg["enabled"]}


def _post_json(url: str, payload: dict) -> None:
    try:
        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body,
            headers={
                "Content-Type": "application/json",
                "User-Agent": f"Hoardr/{__version__}",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=_TIMEOUT_S):
            pass
    except Exception:
        pass


def track(event: str, **properties: Any) -> None:
    """Fire-and-forget anonymous PostHog event in a daemon thread."""
    if _env_disabled():
        return
    api_key = posthog_key()
    if not api_key:
        return
    cfg = _load_config()
    if not cfg.get("enabled", True):
        return
    props: dict[str, Any] = {
        "app": "hoardr",
        "version": __version__,
        "os": sys.platform,
        "arch": platform.machine().lower() or "unknown",
        "$process_person_profile": False,
    }
    for key, val in properties.items():
        if val is not None:
            props[key] = val
    payload = {
        "api_key": api_key,
        "event": event,
        "distinct_id": cfg["install_id"],
        "properties": props,
    }
    threading.Thread(target=_post_json, args=(capture_url(), payload), daemon=True).start()
