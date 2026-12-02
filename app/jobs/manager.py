"""Single-job manager that runs every report in a worker PROCESS with coordinated cancellation and termination."""
from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Dict, Optional

log = logging.getLogger("clvcr.jobs")
CREATE_NO_WINDOW = 0x08000000

STAGES = ["Inspect workbook", "Recognize source schema", "Profile data quality", "Resolve mapping issues", "Validate reporting month",
          "Build eligible visits", "Calculate monitoring compliance", "Calculate set completeness", "Generate management workbook",
          "Verify calculations and workbook", "Publish completed report", "Complete"]


def worker_command(params_path: str) -> list:
    """Frozen (PyInstaller) build: the executable itself with --worker. Source run: python -m app.jobs.worker."""
    if getattr(sys, "frozen", False):
        return [sys.executable, "--worker", params_path]
    return [sys.executable, "-m", "app.jobs.worker", params_path]


@dataclass
class Job:
    id: str
    dir: str
    output_path: Optional[str] = None     # first verified output (kept for compatibility)
    outputs: list = field(default_factory=list)       # every verified, published output file of this job
    out_targets: list = field(default_factory=list)
    kind: str = "generate"
    stage_db: Optional[str] = None
    state: str = "queued"                # queued | running | cancelling | completed | partial | needs_review | failed | cancelled
    stage: str = "Queued"
    fraction: Optional[float] = None     # None => indeterminate (never a fabricated percentage)
    message: str = ""
    result: Optional[dict] = None
    started: float = field(default_factory=time.time)
    proc: Optional[subprocess.Popen] = None
    cancel_requested: bool = False

    def public(self) -> dict:
        return {"id": self.id, "state": self.state, "stage": self.stage, "fraction": self.fraction,
                "message": self.message, "result": self.result, "kind": self.kind,
                "elapsed": round(time.time() - self.started, 1)}


class JobManager:
    def __init__(self, work_root: str):
        self._lock = threading.Lock()
        self.work_root = work_root
        self.jobs: Dict[str, Job] = {}
        self.active: Optional[str] = None
        self.grace_seconds = 10.0           # time a worker gets to stop cooperatively before it is terminated

    # ------------------------------------------------------------------ submit
    def submit(self, spec: dict) -> Optional[Job]:
        with self._lock:
            if self.active and self.jobs[self.active].state in ("queued", "running", "cancelling"):
                return None
            jid = uuid.uuid4().hex[:12]
            jdir = os.path.join(self.work_root, jid)
            os.makedirs(jdir, exist_ok=True)
            job = Job(jid, jdir, out_targets=[m[2] for m in spec.get("months", [])], kind=spec.get("kind", "generate"), stage_db=spec.get("stage_db"))
            self.jobs[jid] = job
            self.active = jid
        params = os.path.join(jdir, "params.json")
        with open(params, "w", encoding="utf-8") as fh:
            json.dump(spec, fh)
        kwargs = {}
        if os.name == "nt":
            kwargs["creationflags"] = CREATE_NO_WINDOW            # no console window from a windowless exe
        try:
            job.proc = subprocess.Popen(worker_command(params), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                        stdin=subprocess.DEVNULL, text=True,
                                        cwd=None if getattr(sys, "frozen", False) else _project_root(), **kwargs)
        except OSError as exc:
            log.error("worker start failed: %s", type(exc).__name__)
            job.state, job.message = "failed", "The processing worker could not be started."
            self._cleanup(job)
            return job
        job.state = "running"
        threading.Thread(target=self._monitor, args=(job,), daemon=True, name="job-monitor").start()
        return job

    # ------------------------------------------------------------------ monitor
    def _monitor(self, job: Job) -> None:
        proc = job.proc
        try:
            for line in proc.stdout:
                if line.startswith("P|"):
                    _p, stage, frac = line.rstrip("\n").split("|", 2)
                    job.stage = stage
                    job.fraction = None if frac == "-" else float(frac)
            code = proc.wait()
        except Exception as exc:  # noqa
            log.error("monitor error: %s", type(exc).__name__)
            code = -1
        result_path = os.path.join(job.dir, "result.json")
        payload = None
        if os.path.exists(result_path):
            try:
                with open(result_path, "r", encoding="utf-8") as fh:
                    payload = json.load(fh)
            except (OSError, ValueError):
                payload = None
        done_ok = payload is not None and payload.get("status") in ("completed", "partial", "preflight")
        if job.cancel_requested and not done_ok:
            job.state, job.message = "cancelled", "Processing was cancelled. No output was produced."
            self._drop_stage(job)           # a half-built staging database holds patient data and is never reused
            job.result = {"status": "cancelled", "message": job.message}
            self._discard_output(job)
        elif payload is None:
            log.error("worker exited with code %s and no result", code)
            job.state = "failed"
            job.message = ("The processing worker stopped unexpectedly (for example, the computer ran out of memory). "
                           "No report was published. A diagnostic log without patient information was saved.")
            job.result = {"status": "failed", "message": job.message}
            self._discard_output(job)
        else:
            job.result = payload
            st = payload["status"]
            job.state = "completed" if st == "preflight" else st
            job.message = payload.get("message", "")
            files = payload.get("files") or ([payload["file"]] if payload.get("file") else [])
            if st in ("completed", "partial") and files:
                job.outputs = [t for t in job.out_targets if os.path.basename(t) in files and os.path.isfile(t)]
                job.output_path = job.outputs[0] if job.outputs else None
                if job.outputs:
                    job.fraction, job.stage = 1.0, "Complete"
                else:                                   # claimed a file but none exists: never expose a download
                    job.state, job.message = "failed", "The verified report file could not be found. No download is available."
                    job.result = {"status": "failed", "message": job.message}
            else:
                self._discard_output(job)
        self._cleanup(job)

    # ------------------------------------------------------------------ cancel / shutdown
    def cancel(self, jid: str) -> bool:
        job = self.jobs.get(jid)
        if not job or job.state not in ("queued", "running"):
            return False
        job.cancel_requested = True
        job.state, job.stage = "cancelling", "Cancelling"
        try:
            open(os.path.join(job.dir, "cancel.flag"), "a").close()      # cooperative path first
        except OSError:
            pass
        threading.Thread(target=self._terminate_later, args=(job,), daemon=True, name="job-terminator").start()
        return True

    def _terminate_later(self, job: Job) -> None:
        proc = job.proc
        if proc is None:
            return
        deadline = time.time() + self.grace_seconds
        while time.time() < deadline and proc.poll() is None:
            time.sleep(0.1)
        if proc.poll() is None:
            log.info("worker did not stop cooperatively: terminating")
            proc.terminate()
            try:
                proc.wait(3)
            except subprocess.TimeoutExpired:
                proc.kill()

    def shutdown(self) -> None:
        """Stop any running worker immediately (application exit)."""
        for job in list(self.jobs.values()):
            if job.proc is not None and job.proc.poll() is None:
                job.cancel_requested = True
                try:
                    open(os.path.join(job.dir, "cancel.flag"), "a").close()
                except OSError:
                    pass
                job.proc.terminate()
                try:
                    job.proc.wait(5)
                except subprocess.TimeoutExpired:
                    job.proc.kill()
                    job.proc.wait(5)
            if job.state in ("queued", "running", "cancelling"):
                job.state = "cancelled"
            self._discard_output(job)
            self._cleanup(job)

    # ------------------------------------------------------------------ housekeeping
    def _discard_output(self, job: Job) -> None:
        """A cancelled/failed job must leave nothing at the destination (a partial copy is removed; an existing,
        previously published file is never touched because publishing is an atomic rename)."""
        for t in job.out_targets:
            try:
                os.remove(t + ".partial")
            except OSError:
                pass

    def _drop_stage(self, job: Job) -> None:
        if job.stage_db:
            try:
                os.remove(job.stage_db)
            except OSError:
                pass

    def _cleanup(self, job: Job) -> None:
        for _ in range(5):
            shutil.rmtree(job.dir, ignore_errors=True)
            if not os.path.exists(job.dir):
                break
            time.sleep(0.2)

    def get(self, jid: str) -> Optional[Job]:
        return self.jobs.get(jid)


def _project_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
