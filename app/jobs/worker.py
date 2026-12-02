"""Worker. Runs in a SEPARATE PROCESS so that cancellation can really terminate it, an out-of-memory or crash cannot take
the web server down, and memory is returned to the OS afterwards.

Job kinds: ``preflight`` (profile the workbook once, keep the staged data for reuse) and ``generate`` (one management
workbook per selected month, all sharing the same staged data).

Protocol (no patient data ever crosses it):
  stdout lines  ``P|<stage>|<fraction or ->``   progress
  result file   JSON payload (aggregate statistics only), written atomically as the last action
  cancel flag   a file ``cancel.flag`` in the job directory (cooperative cancel)
"""
from __future__ import annotations

import json
import os
import signal
import sys
from datetime import datetime
from typing import List, Optional

from app.services.analysis import Cancelled


def month_payload(res, out_name: Optional[str], year: int, month: int) -> dict:
    payload = {"year": year, "month": month, "status": res.status, "message": res.message, "warnings": res.warnings, "errors": res.errors,
               "file": out_name if res.output_path else None, "timings": res.timings, "sheets": res.sheets,
               "diagnostics": res.diagnostics, "issues": res.issues,
               "verification": [{"check": n, "ok": ok, "detail": d} for n, ok, d in res.verification]}
    if res.analysis:
        a = res.analysis
        payload["summary"] = dict(a.counts)
        payload["reconciliation"] = [{"check": n, "ok": ok, "detail": d} for n, ok, d in a.reconciliation] if a.total_visits else []
        payload["set_status"] = a.set_status
        payload["compliance_pct"] = round(100.0 * a.total_compliant / a.total_visits, 4) if a.total_visits else None
        payload["historical_compliance_pct"] = payload["compliance_pct"]
        if a.set_status == "calculated":
            due = a.counts["main_due_visits"]
            payload["main_compliance_pct"] = round(100.0 * a.counts["main_compliant_visits"] / due, 4) if due else None
            payload["set_compliance_pct"] = payload["main_compliance_pct"]
    if res.reconcile:
        payload["worksheets"] = [{"a": r.sheet_a, "b": r.sheet_b, "relation": r.relation, "shared": r.shared_records} for r in res.reconcile.relationships]
    return payload


def overall_status(results: List[dict]) -> str:
    st = [r["status"] for r in results]
    produced = [r for r in results if r.get("file")]
    if produced and all(s == "completed" for s in st):
        return "completed"
    if produced:
        return "partial"
    for s in ("needs_review", "cancelled"):
        if s in st:
            return s
    return "failed"


def _emit(stage: str, frac) -> None:
    sys.stdout.write("P|%s|%s\n" % (stage.replace("|", "/").replace("\n", " "), "-" if frac is None else "%.4f" % frac))
    sys.stdout.flush()


def run_worker(params_path: str) -> int:
    from app.services.generate import (_Invalid, generate_month, prepare, preflight_payload)
    from app.validation.registry import MappingRegistry
    with open(params_path, "r", encoding="utf-8") as fh:
        p = json.load(fh)
    job_dir = os.path.dirname(params_path)
    flag = os.path.join(job_dir, "cancel.flag")
    result_path = os.path.join(job_dir, "result.json")

    def should_cancel() -> bool:
        return os.path.exists(flag)

    def on_term(signum, frame):
        open(flag, "a").close()
    try:
        signal.signal(signal.SIGTERM, on_term)
    except (ValueError, OSError, AttributeError):
        pass
    reg = MappingRegistry(p["registry_dir"]) if p.get("registry_dir") else None
    approvals_fn = reg.approvals_for if reg else None
    overrides, policies = p.get("overrides") or {}, p.get("policies") or {}
    cutoff = datetime.strptime(p["cutoff"], "%Y-%m-%dT%H:%M") if p.get("cutoff") else None
    kind = p.get("kind", "generate")
    first = (p.get("months") or [[None, None, None]])[0]
    try:
        prep = prepare(p["input_path"], p["stage_db"], approvals_fn, overrides, policies, first[0], first[1], _emit, should_cancel, p.get("ignore") or None)
        try:
            if kind == "preflight":
                payload = preflight_payload(prep, os.path.basename(p["input_path"]))
                if reg:
                    reg.audit("preflight", {"file_sha256": prep.sha, "worksheets": sorted(prep.names.values()), "ready": payload["ready"],
                                            "open_issues": [i.kind for i in prep.issues if i.open_blocking], "reused_stage": prep.reused})
            else:
                results = []
                for (y, m, out) in p["months"]:
                    if should_cancel():
                        raise Cancelled()
                    res = generate_month(prep, p["input_path"], out, y, m, job_dir, cutoff, progress=_emit, should_cancel=should_cancel,
                                         row_limit=p.get("row_limit") or 1_048_576, policies=policies, registry=reg)
                    results.append(month_payload(res, os.path.basename(out), y, m))
                payload = dict(results[0]) if len(results) == 1 else {}
                st = overall_status(results)
                payload.update({"status": st, "results": results, "files": [r["file"] for r in results if r.get("file")]})
                if len(results) > 1:
                    ok = sum(1 for r in results if r.get("file"))
                    payload["message"] = "%d of %d selected month(s) were generated and verified." % (ok, len(results))
        finally:
            prep.db.close()
    except _Invalid as exc:
        payload = {"status": "failed", "message": exc.ins.errors[0], "errors": exc.ins.errors, "warnings": exc.ins.warnings}
    except (Cancelled, InterruptedError):
        payload = {"status": "cancelled", "message": "Processing was cancelled. No output was produced."}
    tmp = result_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, default=str)
    os.replace(tmp, result_path)
    return 0


if __name__ == "__main__":
    sys.exit(run_worker(sys.argv[1]))
