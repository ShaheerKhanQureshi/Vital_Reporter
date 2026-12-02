"""Entry point: ChildLifeVitalCompliance.exe -> local server -> default browser."""
from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
import urllib.request
import webbrowser

from app.server import create_server, start_idle_watchdog
from app.utils.paths import data_dir, setup_logging

log = logging.getLogger("clvcr.main")


def _lock_path() -> str:
    return os.path.join(data_dir(), "instance.json")


def _existing_instance_url() -> str:
    """Return the URL of an already running instance (verified by a live request), else ''."""
    try:
        with open(_lock_path(), "r", encoding="utf-8") as fh:
            info = json.load(fh)
        port = int(info["port"])
        urllib.request.urlopen("http://127.0.0.1:%d/static/css/app.css" % port, timeout=1.5).read(10)
        return "http://127.0.0.1:%d/" % port
    except Exception:
        return ""


def _windowless_guard() -> None:
    """A windowed (console=False) PyInstaller build has sys.stdout/stderr = None; make stray writes harmless."""
    for name in ("stdout", "stderr"):
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w"))


def main() -> int:
    _windowless_guard()
    if len(sys.argv) >= 3 and sys.argv[1] == "--worker":          # frozen build re-invokes itself as the report worker
        from app.jobs.worker import run_worker
        return run_worker(sys.argv[2])
    setup_logging()
    existing = _existing_instance_url()
    if existing:
        log.info("another instance is running; opening it")
        webbrowser.open(existing)
        return 0
    httpd, state, port = create_server()
    info = {"port": port, "pid": os.getpid(), "browser_opened": None}

    def write_info():
        tmp = _lock_path() + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(info, fh)
        os.replace(tmp, _lock_path())

    write_info()
    url = "http://127.0.0.1:%d/" % port
    log.info("server started on port %d", port)

    def open_browser():
        try:
            info["browser_opened"] = bool(webbrowser.open(url))
        except Exception:  # noqa
            info["browser_opened"] = False
        write_info()

    threading.Timer(0.6, open_browser).start()
    start_idle_watchdog(state, httpd)
    try:
        httpd.serve_forever(poll_interval=0.3)
    except KeyboardInterrupt:
        pass
    finally:
        state.jobs.shutdown()
        httpd.server_close()
        state.cleanup_uploads()
        try:
            os.remove(_lock_path())
        except OSError:
            pass
        log.info("server stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
