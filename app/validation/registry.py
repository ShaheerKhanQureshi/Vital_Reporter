"""Controlled mapping memory and local audit trail.

* Stores APPROVED FIELD MAPPINGS only (header text, profile id, reviewer, reason, versions) - never patient values.
* An approval applies only to the source profile (header-layout signature) it was approved for; it is never global.
* Approvals can be revoked; revoked mappings are never applied again for that profile.
* The audit log is an append-only JSON-lines file under the local data directory (inherits OS file permissions;
  on Windows that is the user's private LOCALAPPDATA profile). It contains counts, policies and decisions, no identifiers.
"""
from __future__ import annotations

import getpass
import json
import os
import threading
from datetime import datetime, timezone
from typing import Dict, Iterable, List, Optional, Tuple

from app.config import CONFIG_VERSION, ENGINE_VERSION
from app.validation.schema_mapper import ALIAS_REGISTRY_VERSION, CANONICAL_FIELDS, normalize_header

_LOCK = threading.Lock()


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _os_user() -> str:
    try:
        return getpass.getuser()
    except Exception:
        return "unknown"


def _restrict(path: str) -> None:
    try:
        os.chmod(path, 0o600)        # owner-only on POSIX; on Windows the per-user profile ACL applies
    except OSError:
        pass


class MappingRegistry:
    """JSON file: {"version":1,"approvals":[{...}]}. Each approval is a dict (see ``approve``)."""

    def __init__(self, directory: str):
        os.makedirs(directory, exist_ok=True)
        self.path = os.path.join(directory, "mapping_registry.json")
        self.audit_path = os.path.join(directory, "audit_log.jsonl")

    # ---------------------------------------------------------------- persistence
    def _load(self) -> dict:
        if not os.path.isfile(self.path):
            return {"version": 1, "approvals": []}
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                d = json.load(fh)
            if isinstance(d, dict) and isinstance(d.get("approvals"), list):
                return d
        except (OSError, ValueError):
            pass
        return {"version": 1, "approvals": [], "load_error": True}

    def _save(self, d: dict) -> None:
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(d, fh, indent=2)
        os.replace(tmp, self.path)
        _restrict(self.path)

    # ---------------------------------------------------------------- queries
    def approvals_for(self, profile: str) -> Tuple[Dict[str, str], List[Tuple[str, str]]]:
        """Return (active canonical->header, revoked [(canonical, header)]) for ONE source profile."""
        active: Dict[str, str] = {}
        revoked: Dict[Tuple[str, str], bool] = {}
        for a in self._load()["approvals"]:                 # chronological: the latest decision for a (field, header) wins
            if a.get("profile") != profile:
                continue
            key = (a["canonical"], a["header"])
            if a.get("status") == "approved":
                active[a["canonical"]] = a["header"]
                revoked.pop(key, None)
            elif a.get("status") == "revoked":
                revoked[key] = True
                if active.get(a["canonical"]) == a["header"]:
                    del active[a["canonical"]]
        return active, list(revoked)

    def list_all(self) -> List[dict]:
        return self._load()["approvals"]

    # ---------------------------------------------------------------- commands
    def approve(self, profile: str, canonical: str, header: str, reviewer: str, reason: str, sheets: Iterable[str] = (),
                file_sha256: str = "", validation: Optional[dict] = None) -> dict:
        reviewer, reason = (reviewer or "").strip(), (reason or "").strip()
        if canonical not in CANONICAL_FIELDS:
            raise ValueError("Unknown canonical field.")
        if len(reviewer) < 2 or len(reason) < 3:
            raise ValueError("A reviewer name and an approval reason or reference are required.")
        rec = {"id": "%s:%s:%s" % (profile, canonical, normalize_header(header)), "status": "approved", "canonical": canonical,
               "header": header, "profile": profile, "reviewer": reviewer, "os_user": _os_user(), "approved_at": _now(),
               "reason": reason, "config_version": CONFIG_VERSION, "software_version": ENGINE_VERSION,
               "alias_registry_version": ALIAS_REGISTRY_VERSION, "sheets": list(sheets), "file_sha256": file_sha256,
               "validation": validation or {}}
        with _LOCK:
            d = self._load()
            d["approvals"].append(rec)
            self._save(d)
        self.audit("mapping_approved", {k: rec[k] for k in ("canonical", "header", "profile", "reviewer", "reason", "sheets")})
        return rec

    def revoke(self, profile: str, canonical: str, header: str, reviewer: str, reason: str) -> dict:
        reviewer, reason = (reviewer or "").strip(), (reason or "").strip()
        if len(reviewer) < 2 or len(reason) < 3:
            raise ValueError("A reviewer name and a revocation reason are required.")
        rec = {"id": "%s:%s:%s" % (profile, canonical, normalize_header(header)), "status": "revoked", "canonical": canonical,
               "header": header, "profile": profile, "reviewer": reviewer, "os_user": _os_user(), "approved_at": _now(),
               "reason": reason, "config_version": CONFIG_VERSION, "software_version": ENGINE_VERSION}
        with _LOCK:
            d = self._load()
            d["approvals"].append(rec)
            self._save(d)
        self.audit("mapping_revoked", {k: rec[k] for k in ("canonical", "header", "profile", "reviewer", "reason")})
        return rec

    # ---------------------------------------------------------------- audit
    def audit(self, event: str, details: dict) -> None:
        line = json.dumps({"ts": _now(), "event": event, "engine": ENGINE_VERSION, "config": CONFIG_VERSION, "details": details},
                          default=str, sort_keys=True)
        with _LOCK:
            new = not os.path.exists(self.audit_path)
            with open(self.audit_path, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
            if new:
                _restrict(self.audit_path)

    def read_audit(self, limit: int = 200) -> List[dict]:
        if not os.path.isfile(self.audit_path):
            return []
        out = []
        with open(self.audit_path, "r", encoding="utf-8") as fh:
            for line in fh.readlines()[-limit:]:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    pass
        return out
