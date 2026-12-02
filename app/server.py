"""Local-only HTTP application server (127.0.0.1). Pure standard library: no third-party web framework is
needed, which keeps the Windows bundle small and removes a dependency-compatibility risk.

Security model
--------------
* Bound to 127.0.0.1 only; random free port.
* Every request: Host header must be the exact local address (blocks DNS rebinding).
* Every /api request: per-run session token header (embedded in the served page only).
* State-changing requests: Origin/Referer must be this server (CSRF).
* Upload: streamed to a controlled directory, size-capped, extension + package validated.
* Responses carry a strict Content-Security-Policy; all assets are served locally (no CDN).
"""
from __future__ import annotations

import json
import logging
import mimetypes
import os
import shutil
import socket
import threading
import time
import uuid
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import List, Dict, Optional
from urllib.parse import parse_qs, urlparse

from app.config import CONFIG_VERSION, DEFAULT_CONFIG, ENGINE_VERSION
from app.jobs.manager import JobManager
from app.validation.registry import MappingRegistry
from app.validation.schema_mapper import CANONICAL_FIELDS
from app.security.guard import MAX_UPLOAD_BYTES, Guard, safe_filename, validate_xlsx_magic, within
from app.services.generate import default_output_name, inspect_input
from app.utils.paths import data_dir, resource_path, subdir

log = logging.getLogger("clvcr.server")


class AppState:
    def __init__(self, guard: Guard):
        self.guard = guard
        self.uploads = subdir("uploads")
        self.outputs = subdir("outputs")
        self.work = subdir("work")
        self.jobs = JobManager(self.work)
        self.files: Dict[str, dict] = {}
        self.shutdown_cb = None
        self.registry = MappingRegistry(os.path.join(data_dir(), "registry"))
        self.policies: Dict[str, Dict[str, bool]] = {}     # file_id -> approved exclusion policies (recorded in the audit log)
        self.overrides: Dict[str, Dict[str, str]] = {}     # file_id -> reviewer-selected columns for this run
        self.ignored: Dict[str, List[str]] = {}            # file_id -> optional columns the reviewer chose to ignore (never mandatory ones)
        self.last_ping = time.time()       # heartbeat from the open browser page (idle-exit watchdog)
        self.had_ping = False

    def cleanup_uploads(self):
        shutil.rmtree(self.uploads, ignore_errors=True)
        shutil.rmtree(self.work, ignore_errors=True)


def find_free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def make_handler(state: AppState):
    guard = state.guard
    static_root = resource_path("frontend", "static")
    template = resource_path("frontend", "templates", "index.html")

    class Handler(BaseHTTPRequestHandler):
        server_version = "CLVCR"
        protocol_version = "HTTP/1.1"
        timeout = 120                      # slow / stalled clients cannot hold a thread forever

        def log_message(self, fmt, *args):      # never log URLs/queries (they may carry file names)
            log.debug("http %s", args[1] if len(args) > 1 else "")

        # ---------------------------------------------------------------- helpers
        def _send(self, code: int, body: bytes, ctype: str = "application/json", extra: Optional[dict] = None):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; connect-src 'self'; "
                             "frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, obj) -> None:
            self._send(code, json.dumps(obj, default=str).encode("utf-8"))

        def _guard_ok(self, api: bool, mutating: bool) -> bool:
            if not guard.host_ok(self.headers.get("Host")):
                self._json(421, {"error": "Invalid host."})
                return False
            if api:
                supplied = self.headers.get("X-CL-Token")
                if supplied is None and self.path.startswith("/api/download/"):      # plain <a download> cannot set headers
                    supplied = (parse_qs(urlparse(self.path).query).get("t") or [None])[0]
                if not guard.token_ok(supplied):
                    self._json(403, {"error": "Missing or invalid session token. Reload the page."})
                    return False
                if mutating and not guard.origin_ok(self.headers.get("Origin"), self.headers.get("Referer")):
                    self._json(403, {"error": "Cross-origin request rejected."})
                    return False
            return True

        def _body_json(self) -> dict:
            n = int(self.headers.get("Content-Length") or 0)
            if n > 100_000:
                return {}
            try:
                return json.loads(self.rfile.read(n) or b"{}")
            except ValueError:
                return {}

        # ---------------------------------------------------------------- GET
        def do_GET(self):
            u = urlparse(self.path)
            if u.path == "/" or u.path == "/index.html":
                if not self._guard_ok(False, False):
                    return
                with open(template, "r", encoding="utf-8") as fh:
                    html = fh.read().replace("{{TOKEN}}", guard.token).replace("{{ENGINE}}", ENGINE_VERSION).replace("{{CONFIG}}", CONFIG_VERSION)
                return self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")
            if u.path.startswith("/static/"):
                if not self._guard_ok(False, False):
                    return
                rel = u.path[len("/static/"):]
                full = os.path.join(static_root, *rel.split("/"))
                if not within(static_root, full) or not os.path.isfile(full):
                    return self._json(404, {"error": "Not found."})
                ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
                with open(full, "rb") as fh:
                    return self._send(200, fh.read(), ctype)
            if not u.path.startswith("/api/"):
                return self._json(404, {"error": "Not found."})
            if not self._guard_ok(True, False):
                return
            if u.path == "/api/ping":
                state.last_ping, state.had_ping = time.time(), True
                return self._json(200, {"ok": True})
            if u.path == "/api/settings":
                return self._json(200, {"engine": ENGINE_VERSION, "config": CONFIG_VERSION, "rows": [list(r) for r in DEFAULT_CONFIG.as_rows()],
                                        "outputs_dir": state.outputs})
            if u.path == "/api/mapping/registry":
                return self._json(200, {"approvals": state.registry.list_all()})
            if u.path == "/api/audit":
                return self._json(200, {"events": state.registry.read_audit(100)})
            if u.path.startswith("/api/job/"):
                job = state.jobs.get(u.path.rsplit("/", 1)[-1])
                return self._json(200, job.public()) if job else self._json(404, {"error": "Unknown job."})
            if u.path.startswith("/api/download/"):
                job = state.jobs.get(u.path.rsplit("/", 1)[-1])
                q = parse_qs(u.query)
                try:
                    idx = int((q.get("i") or ["0"])[0])
                except ValueError:
                    idx = -1
                ok_state = job is not None and job.state in ("completed", "partial") and 0 <= idx < len(job.outputs)
                path = job.outputs[idx] if ok_state else None
                if not path or not os.path.isfile(path) or not within(state.outputs, path):
                    return self._json(404, {"error": "No finished, verified report is available for this job."})
                size = os.path.getsize(path)
                self.send_response(200)
                self.send_header("Content-Type", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
                self.send_header("Content-Length", str(size))
                self.send_header("Content-Disposition", 'attachment; filename="%s"' % os.path.basename(path))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                with open(path, "rb") as fh:
                    shutil.copyfileobj(fh, self.wfile, 1024 * 1024)
                return
            return self._json(404, {"error": "Not found."})

        # ---------------------------------------------------------------- POST
        def do_POST(self):
            u = urlparse(self.path)
            if not u.path.startswith("/api/") or not self._guard_ok(True, True):
                if not u.path.startswith("/api/"):
                    self._json(404, {"error": "Not found."})
                return
            if u.path != "/api/upload" and not (self.headers.get("Content-Type") or "").startswith("application/json"):
                return self._json(415, {"error": "Unsupported content type."})
            try:
                if u.path == "/api/upload":
                    return self._upload(u)
                if u.path == "/api/inspect":
                    return self._inspect()
                if u.path == "/api/generate":
                    return self._generate()
                if u.path == "/api/preflight":
                    return self._preflight()
                if u.path == "/api/mapping/approve":
                    return self._approve_mapping()
                if u.path == "/api/mapping/revoke":
                    return self._revoke_mapping()
                if u.path == "/api/mapping/select":
                    return self._select_column()
                if u.path == "/api/column/ignore":
                    return self._ignore_column()
                if u.path == "/api/policy/approve":
                    return self._approve_policy()
                if u.path.startswith("/api/cancel/"):
                    return self._json(200, {"ok": state.jobs.cancel(u.path.rsplit("/", 1)[-1])})
                if u.path == "/api/clear":
                    self._body_json()
                    for fid, f in state.files.items():
                        for pth in (f["path"], self._stage_path(fid)):
                            try:
                                os.remove(pth)
                            except OSError:
                                pass
                    state.files.clear()
                    state.policies.clear()
                    state.overrides.clear()
                    state.ignored.clear()
                    return self._json(200, {"ok": True})
                if u.path == "/api/open-folder":
                    if hasattr(os, "startfile"):
                        os.startfile(state.outputs)  # type: ignore[attr-defined]
                        return self._json(200, {"ok": True})
                    return self._json(200, {"ok": False, "path": state.outputs})
                if u.path == "/api/exit":
                    self._json(200, {"ok": True})
                    state.jobs.shutdown()                      # stop any running worker before the server stops
                    if state.shutdown_cb:
                        threading.Thread(target=state.shutdown_cb, daemon=True).start()
                    return
            except Exception as exc:  # noqa
                log.error("request failed: %s", type(exc).__name__)
                return self._json(500, {"error": "The request could not be completed."})
            return self._json(404, {"error": "Not found."})

        def _upload(self, u):
            q = parse_qs(u.query)
            name = safe_filename(q.get("name", ["upload.xlsx"])[0])
            if not name.lower().endswith(".xlsx"):
                return self._json(400, {"error": "Only .xlsx workbooks are accepted."})
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0 or n > MAX_UPLOAD_BYTES:
                return self._json(413, {"error": "The file is empty or larger than the %d GB limit." % (MAX_UPLOAD_BYTES // 1024 ** 3)})
            fid = uuid.uuid4().hex[:12]
            dest = os.path.join(state.uploads, fid + ".xlsx")
            got = 0
            with open(dest, "wb") as out:
                while got < n:
                    chunk = self.rfile.read(min(1024 * 1024, n - got))
                    if not chunk:
                        break
                    out.write(chunk)
                    got += len(chunk)
            if got != n:
                os.remove(dest)
                return self._json(400, {"error": "The upload was interrupted."})
            err = validate_xlsx_magic(dest)
            if err:
                os.remove(dest)
                return self._json(400, {"error": err})
            state.files[fid] = {"path": dest, "name": name, "size": got}
            return self._json(200, {"file_id": fid, "name": name, "size": got})

        def _stage_path(self, fid: str) -> str:
            return os.path.join(state.work, "stage_%s.sqlite" % fid)

        def _file(self, d):
            f = state.files.get(d.get("file_id"))
            if not f:
                self._json(404, {"error": "Unknown file. Select the workbook again."})
            return f

        def _inspect(self):
            d = self._body_json()
            f = self._file(d)
            if not f:
                return
            month = int(d.get("month") or 0) or None
            ins = inspect_input(f["path"], int(d.get("year") or 0) or None, month, state.registry.approvals_for, state.overrides.get(d["file_id"]), state.ignored.get(d["file_id"]))
            maps = [{"sheet": sc.sheet.name, "profile": sc.profile, "missing_required": sc.missing_required, "readings_missing": sc.readings_missing,
                     "unknown": [m.header for m in sc.mapping.unknown], "conditional": [{"header": m.header, "canonical": m.canonical} for m in sc.mapping.pending_conditional],
                     "collisions": [{"canonical": c.canonical, "headers": c.headers, "kind": c.kind} for c in sc.mapping.collisions]} for sc in ins.schemas]
            return self._json(200, {"ok": ins.ok, "errors": ins.errors, "warnings": ins.warnings, "info": ins.info, "sheets": ins.sheets, "mapping": maps})

        def _spec_common(self, d, f):
            fid = d["file_id"]
            return {"input_path": f["path"], "stage_db": self._stage_path(fid), "registry_dir": os.path.dirname(state.registry.path),
                    "overrides": state.overrides.get(fid, {}), "policies": state.policies.get(fid, {}), "ignore": state.ignored.get(fid, [])}

        def _preflight(self):
            d = self._body_json()
            f = self._file(d)
            if not f:
                return
            spec = dict(self._spec_common(d, f), kind="preflight", months=[])
            job = state.jobs.submit(spec)
            if job is None:
                return self._json(409, {"error": "Another job is still running."})
            return self._json(200, {"job_id": job.id})

        def _profile_for(self, f, header, canonical, d):
            """Re-derive the source profile from the file itself (never trust the client) and check the header exists."""
            ins = inspect_input(f["path"], None, None, state.registry.approvals_for, None)
            for sc in ins.schemas:
                if header in sc.all_headers and (not d.get("profile") or d.get("profile") == sc.profile):
                    return sc
            return None

        def _approve_mapping(self):
            d = self._body_json()
            f = self._file(d)
            if not f:
                return
            canonical, header = str(d.get("canonical") or ""), str(d.get("header") or "")
            if canonical not in CANONICAL_FIELDS:
                return self._json(400, {"error": "Choose a valid target field."})
            sc = self._profile_for(f, header, canonical, d)
            if sc is None:
                return self._json(400, {"error": "That column was not found in the selected workbook."})
            try:
                from app.services.generate import file_sha256
                rec = state.registry.approve(sc.profile, canonical, header, d.get("reviewer"), d.get("reason"), [sc.sheet.name], file_sha256(f["path"]),
                                             {"sample_checked": True})
            except ValueError as exc:
                return self._json(400, {"error": str(exc)})
            return self._json(200, {"ok": True, "id": rec["id"]})

        def _revoke_mapping(self):
            d = self._body_json()
            try:
                rec = state.registry.revoke(str(d.get("profile") or ""), str(d.get("canonical") or ""), str(d.get("header") or ""), d.get("reviewer"), d.get("reason"))
            except ValueError as exc:
                return self._json(400, {"error": str(exc)})
            return self._json(200, {"ok": True, "id": rec["id"]})

        def _select_column(self):
            """Collision / missing-field resolution for THIS run only (not remembered, not an approval)."""
            d = self._body_json()
            f = self._file(d)
            if not f:
                return
            canonical, header = str(d.get("canonical") or ""), str(d.get("header") or "")
            if canonical not in CANONICAL_FIELDS:
                return self._json(400, {"error": "Choose a valid target field."})
            if d.get("clear"):
                state.overrides.get(d["file_id"], {}).pop(canonical, None)
            else:
                if self._profile_for(f, header, canonical, d) is None:
                    return self._json(400, {"error": "That column was not found in the selected workbook."})
                state.overrides.setdefault(d["file_id"], {})[canonical] = header
                state.registry.audit("column_selected_for_run", {"canonical": canonical, "header": header})
            return self._json(200, {"ok": True})

        def _ignore_column(self):
            """Ignore an OPTIONAL source column for this run. Columns feeding a mandatory field or one of the five mandatory
            vital parameters (primary or _M) can never be ignored; BloodSugar-type columns are ignored automatically."""
            from app.validation.schema_mapper import PROTECTED_FROM_IGNORE, classify_header
            d = self._body_json()
            f = self._file(d)
            if not f:
                return
            header = str(d.get("header") or "")
            if self._profile_for(f, header, "", d) is None:
                return self._json(400, {"error": "That column was not found in the selected workbook."})
            canon = classify_header(header)[1]
            if canon in PROTECTED_FROM_IGNORE:
                return self._json(400, {"error": "This column feeds a mandatory field or one of the five mandatory vital parameters and cannot be ignored."})
            lst = state.ignored.setdefault(d["file_id"], [])
            if d.get("restore"):
                if header in lst:
                    lst.remove(header)
            elif header not in lst:
                lst.append(header)
            state.registry.audit("column_ignore_restored" if d.get("restore") else "column_ignored", {"header": header})
            return self._json(200, {"ok": True})

        def _approve_policy(self):
            d = self._body_json()
            f = self._file(d)
            if not f:
                return
            policy = str(d.get("policy") or "")
            if policy not in ("exclude_unknown_priority", "exclude_site_conflicts", "allow_mixed_layouts"):
                return self._json(400, {"error": "Unknown policy."})
            reviewer, reason = str(d.get("reviewer") or "").strip(), str(d.get("reason") or "").strip()
            if len(reviewer) < 2 or len(reason) < 3:
                return self._json(400, {"error": "A reviewer name and a reason are required to approve an exclusion policy."})
            if d.get("revoke"):
                state.policies.get(d["file_id"], {}).pop(policy, None)
            else:
                state.policies.setdefault(d["file_id"], {})[policy] = True
            state.registry.audit("policy_revoked" if d.get("revoke") else "policy_approved", {"policy": policy, "reviewer": reviewer, "reason": reason})
            return self._json(200, {"ok": True})

        def _generate(self):
            d = self._body_json()
            f = self._file(d)
            if not f:
                return
            months = d.get("months")
            if not months:
                months = [{"year": d.get("year"), "month": d.get("month")}]
            try:
                chosen = []
                for m in months:
                    y, mo = int(m["year"]), int(m["month"])
                    assert 2000 <= y <= 2100 and 1 <= mo <= 12
                    chosen.append((y, mo))
                assert 1 <= len(chosen) <= 12 and len(set(chosen)) == len(chosen)
            except Exception:
                return self._json(400, {"error": "Choose valid reporting months."})
            cutoff = None
            if d.get("cutoff"):
                try:
                    cutoff = datetime.strptime(d["cutoff"], "%Y-%m-%dT%H:%M")
                except ValueError:
                    return self._json(400, {"error": "The reporting cutoff is not a valid date and time."})
            plan = []
            stamp = datetime.now().strftime("%H%M%S")
            for y, mo in chosen:
                name = default_output_name(y, mo)
                out = os.path.join(state.outputs, name)
                if os.path.exists(out):
                    out = os.path.join(state.outputs, "%s_%s.xlsx" % (name[:-5], stamp))
                plan.append([y, mo, out])
            spec = dict(self._spec_common(d, f), kind="generate", months=plan, cutoff=d.get("cutoff") or None)
            job = state.jobs.submit(spec)
            if job is None:
                return self._json(409, {"error": "Another job is still running."})
            return self._json(200, {"job_id": job.id})

    return Handler


def start_idle_watchdog(state: "AppState", httpd, idle_seconds: int = 900) -> threading.Thread:
    """Stop the server when the page has not pinged for ``idle_seconds`` and no report is running, so closing the
    browser tab can never leave an orphan background process for long."""
    def run():
        while True:
            time.sleep(15)
            job = state.jobs.jobs.get(state.jobs.active) if state.jobs.active else None
            if job and job.state in ("queued", "running", "cancelling"):
                state.last_ping = time.time()
                continue
            if time.time() - state.last_ping > idle_seconds:
                log.info("idle timeout: shutting down")
                httpd.shutdown()
                return
    t = threading.Thread(target=run, daemon=True, name="idle-watchdog")
    t.start()
    return t


def create_server(port: int = 0):
    port = port or find_free_port()
    guard = Guard(port)
    state = AppState(guard)
    httpd = ThreadingHTTPServer(("127.0.0.1", port), make_handler(state))
    httpd.daemon_threads = True
    state.shutdown_cb = lambda: (time.sleep(0.3), httpd.shutdown())
    return httpd, state, port
