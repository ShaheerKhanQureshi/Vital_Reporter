"""Resource and data-directory resolution (works from source and from a PyInstaller bundle)."""
from __future__ import annotations

import logging
import os
import sys
from logging.handlers import RotatingFileHandler


def resource_path(*parts: str) -> str:
    base = getattr(sys, "_MEIPASS", None) or os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(base, *parts)


def data_dir() -> str:
    root = os.environ.get("CLVCR_DATA_DIR")
    if not root:
        root = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "ChildLifeVitalCompliance")
    os.makedirs(root, exist_ok=True)
    return root


def subdir(name: str) -> str:
    p = os.path.join(data_dir(), name)
    os.makedirs(p, exist_ok=True)
    return p


def setup_logging() -> str:
    """Rotating diagnostic log. Messages must never contain patient identifiers (callers log counts only)."""
    path = os.path.join(subdir("logs"), "app.log")
    h = RotatingFileHandler(path, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger("clvcr")
    root.setLevel(logging.INFO)
    if not root.handlers:
        root.addHandler(h)
    return path
