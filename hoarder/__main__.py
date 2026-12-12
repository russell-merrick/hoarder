"""Entrypoint for `python -m hoarder` and frozen desktop bundles (Hoarder.exe / Hoarder.app)."""

from __future__ import annotations

import argparse
import sys
import threading

from hoarder import __version__, telemetry
from hoarder.desktop import (
    DEFAULT_PORT,
    ensure_stdio,
    is_server_alive,
    open_app_window,
    sync_bundled_plugins_macos,
)
from hoarder.paths import is_frozen


def _dispatch_internal(argv: list[str]) -> int | None:
    """Handle hidden subprocess modes so frozen bundles can spawn Serum workers cleanly."""
    if not argv:
        return None
    flag = argv[0]
    if flag == "--internal-serum-worker":
        sys.argv = [sys.argv[0], *argv[1:]]
        from hoarder.reroll.serum_host.cli_worker import main as worker_main

        return int(worker_main() or 0)
    if flag == "--internal-serum-render":
        sys.argv = [sys.argv[0], *argv[1:]]
        from hoarder.reroll.serum_host.cli_render import main as render_main

        return int(render_main() or 0)
    if flag == "--internal-serum-editor":
        sys.argv = [sys.argv[0], *argv[1:]]
        from hoarder.reroll.serum_host.cli_open_editor import main as editor_main

        return int(editor_main() or 0)
    return None


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    internal_rc = _dispatch_internal(raw)
    if internal_rc is not None:
        return internal_rc

    parser = argparse.ArgumentParser(prog="hoarder", description="Hoarder local music studio")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--open", action="store_true", dest="open_window", help="Open the standalone desktop app window")
    parser.add_argument("--no-browser", action="store_true", help="Run the server only without opening a window")
    args = parser.parse_args(raw)

    ensure_stdio()
    sync_bundled_plugins_macos()

    should_open = (is_frozen() or args.open_window) and not args.no_browser
    url = f"http://127.0.0.1:{args.port}"

    # Single-instance reuse: if Hoarder is already running on this port, open/focus the window and exit.
    if should_open and is_server_alive(args.port):
        open_app_window(url)
        return 0

    import uvicorn
    from hoarder.app import app

    telemetry.track("hoarder_launch", frozen=is_frozen())

    if sys.stdout is not None:
        print(f"Hoarder {__version__} at {url}", flush=True)

    if should_open:
        threading.Timer(0.8, lambda: open_app_window(url)).start()

    use_colors = bool(sys.stdout is not None and hasattr(sys.stdout, "isatty") and sys.stdout.isatty())
    uvicorn.run(app, host="127.0.0.1", port=args.port, reload=False, log_level="info", use_colors=use_colors)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
