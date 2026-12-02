"""Local request protection: session token, Host/Origin allow-lists, safe paths and upload validation."""
from __future__ import annotations

import hmac
import os
import re
import secrets
import zipfile
from typing import Optional

MAX_UPLOAD_BYTES = 2 * 1024 ** 3
_SAFE_NAME = re.compile(r"[^A-Za-z0-9._ \-()]")


class Guard:
    def __init__(self, port: int):
        self.port = port
        self.token = secrets.token_urlsafe(32)
        self.allowed_hosts = {"127.0.0.1:%d" % port, "localhost:%d" % port}
        self.allowed_origins = {"http://127.0.0.1:%d" % port, "http://localhost:%d" % port}

    def host_ok(self, host: Optional[str]) -> bool:
        return (host or "").lower() in self.allowed_hosts

    def origin_ok(self, origin: Optional[str], referer: Optional[str]) -> bool:
        """State-changing requests must come from this very page (CSRF protection)."""
        if origin:
            return origin in self.allowed_origins
        if referer:
            return any(referer.startswith(o + "/") or referer == o for o in self.allowed_origins)
        return False

    def token_ok(self, supplied: Optional[str]) -> bool:
        return bool(supplied) and hmac.compare_digest(supplied, self.token)


def safe_filename(name: str) -> str:
    base = os.path.basename((name or "").replace("\\", "/"))
    base = _SAFE_NAME.sub("_", base).strip(" .")
    return base[:120] or "upload.xlsx"


def within(base: str, candidate: str) -> bool:
    b, c = os.path.realpath(base), os.path.realpath(candidate)
    return c == b or c.startswith(b + os.sep)


def validate_xlsx_magic(path: str) -> Optional[str]:
    """Return an error message if the file is not a plausible .xlsx package, else None."""
    try:
        with open(path, "rb") as fh:
            if fh.read(4) != b"PK\x03\x04":
                return "The selected file is not an Excel .xlsx workbook."
        with zipfile.ZipFile(path) as zf:
            if "xl/workbook.xml" not in zf.namelist():
                return "The selected file is not an Excel .xlsx workbook."
            if any(n.lower().endswith(".bin") and "vba" in n.lower() for n in zf.namelist()):
                return "Workbooks containing macros are not accepted."
    except zipfile.BadZipFile:
        return "The selected file is not a valid .xlsx workbook."
    return None
