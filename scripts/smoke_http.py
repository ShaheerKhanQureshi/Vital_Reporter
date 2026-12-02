"""End-to-end HTTP smoke test of a RUNNING application instance (source run or packaged exe).

It exercises exactly what a browser does, including the protections: session token, JSON content type, Origin check,
upload, validation, background generation, download, cancellation of a running worker, and clean shutdown.
All data is synthetic. usage:
    python scripts/smoke_http.py --data-dir <CLVCR_DATA_DIR of the running instance> [--require-browser] [--pid N]
Exit code 0 only if every check passes.
"""
import argparse, json, os, re, sys, tempfile, time, urllib.error, urllib.request

try:
    import xlsxwriter
except ImportError:                                    # pragma: no cover
    xlsxwriter = None

HEADERS = ["MRNo", "VisitNo", "adm_no", "ER", "Priority", "Ward_Category", "VitalOrder", "MaxVitalOrder", "CheckType", "AdmissionTime",
           "GapMeasuredFrom", "VitalTime", "GapMinutes", "AllowedMinutes", "IsLastSet", "DISCHARGE_DATE", "MinsToDischarge", "LOS",
           "RowResult", "ComplianceCheck", "VITAL_COMPLIANCE_VISIT"]
OCT1 = 46296.0                                           # 2026-10-01 in the 1900 date system


def make_input(path, visits):
    wb = xlsxwriter.Workbook(path, {"constant_memory": True})
    ws = wb.add_worksheet("Raw")
    for j, h in enumerate(HEADERS):
        ws.write_string(1, 1 + j, h)
    r = 2
    for v in range(visits):
        adm = OCT1 + 1 + (v % 20) + (v % 7) / 24.0
        dis = adm + 10.0 / 24.0
        for k in range(6):
            row = {"MRNo": 900000000 + v, "VisitNo": 1, "adm_no": 5000 + v, "ER": "ASH" if v % 2 else "LGH", "Priority": 2,
                   "Ward_Category": "Peads Resus" if v % 3 else "Peads observation", "AdmissionTime": adm,
                   "VitalTime": adm + (k + 1) * 100 / 1440.0, "DISCHARGE_DATE": dis}
            for j, h in enumerate(HEADERS):
                val = row.get(h)
                if val is not None:
                    (ws.write_string if isinstance(val, str) else ws.write_number)(r, 1 + j, val)
            r += 1
    wb.close()


def pid_alive(pid):
    """Portable liveness test. NEVER use os.kill(pid, 0) on Windows: there it calls TerminateProcess."""
    if os.name == "nt":
        import ctypes
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, pid)           # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        k32.GetExitCodeProcess(h, ctypes.byref(code))
        k32.CloseHandle(h)
        return code.value == 259                          # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    # a zombie child that was never waited for still "exists"; treat state Z as exited
    try:
        with open("/proc/%d/stat" % pid) as fh:
            return fh.read().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return True


class Client:
    def __init__(self, port, token):
        self.base, self.token = "http://127.0.0.1:%d" % port, token

    def call(self, method, path, body=None, raw=None, headers=None, json_ct=True):
        h = {"X-CL-Token": self.token, "Origin": self.base}
        if json_ct:
            h["Content-Type"] = "application/json"
        if headers is not None:
            h = headers
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        try:
            r = urllib.request.urlopen(urllib.request.Request(self.base + path, data=data, method=method, headers=h), timeout=120)
            return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()
        except (urllib.error.URLError, ConnectionError, OSError):
            return 0, b""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", required=True)
    ap.add_argument("--require-browser", action="store_true")
    ap.add_argument("--pid", type=int, default=0)
    ap.add_argument("--big-visits", type=int, default=12000)
    a = ap.parse_args()
    results = []

    def check(name, ok, detail=""):
        results.append(ok)
        print("%s  %s  %s" % ("PASS" if ok else "FAIL", name, detail), flush=True)

    info_path = os.path.join(a.data_dir, "instance.json")
    for _ in range(80):
        if os.path.exists(info_path):
            break
        time.sleep(0.25)
    info = json.load(open(info_path))
    port = info["port"]
    for _ in range(40):                                     # the browser launch result is recorded shortly after start
        info = json.load(open(info_path))
        if info.get("browser_opened") is not None:
            break
        time.sleep(0.25)
    if a.require_browser:
        check("Default browser launch was requested and reported success", info.get("browser_opened") is True, str(info.get("browser_opened")))
    else:
        print("INFO  browser_opened =", info.get("browser_opened"))
    html = urllib.request.urlopen("http://127.0.0.1:%d/" % port).read().decode()
    token = re.search(r'cl-token" content="([^"]+)"', html).group(1)
    c = Client(port, token)
    check("GUI page served from 127.0.0.1", "ChildLife Vital Compliance Reporter" in html)
    check("Static assets served", c.call("GET", "/static/css/app.css", headers={})[0] == 200)
    check("API without session token is refused", c.call("GET", "/api/settings", headers={})[0] == 403)
    check("Cross-origin POST is refused", c.call("POST", "/api/clear", {}, headers={"X-CL-Token": token, "Origin": "http://evil.example",
                                                                                      "Content-Type": "application/json"})[0] == 403)
    check("POST without JSON content type is refused (415)", c.call("POST", "/api/clear", b"{}", raw=b"{}", json_ct=False)[0] == 415)

    tmp = tempfile.mkdtemp()
    small, big = os.path.join(tmp, "small.xlsx"), os.path.join(tmp, "big.xlsx")
    make_input(small, 30)
    st, b = c.call("POST", "/api/upload?name=small.xlsx", raw=open(small, "rb").read(), headers={"X-CL-Token": token, "Origin": c.base})
    check("Upload of an .xlsx workbook", st == 200, str(st))
    fid = json.loads(b)["file_id"]
    st, b = c.call("POST", "/api/inspect", {"file_id": fid, "year": 2026, "month": 10})
    check("Workbook inspection / validation", st == 200 and json.loads(b)["ok"])
    st, b = c.call("POST", "/api/preflight", {"file_id": fid})
    check("Preflight starts a background job", st == 200, str(st))
    pj = json.loads(b)["job_id"]
    for _ in range(240):
        j = json.loads(c.call("GET", "/api/job/" + pj)[1])
        if j["state"] not in ("queued", "running"):
            break
        time.sleep(0.4)
    pre = j.get("result") or {}
    check("Preflight finished: complete scan, ready = Yes, months detected", pre.get("status") == "preflight" and pre.get("ready") == "Yes"
          and pre.get("scan") == "complete" and bool(pre.get("months")), str(pre.get("ready")))
    st, _ = c.call("GET", "/api/download/%s?t=%s" % (pj, token), headers={})
    check("No download for a preflight job (no file exists)", st == 404, str(st))
    st, b = c.call("POST", "/api/generate", {"file_id": fid, "months": [{"year": 2026, "month": 10}]})
    check("Generate starts a background job", st == 200, str(st))
    jid = json.loads(b)["job_id"]
    st2, _ = c.call("POST", "/api/generate", {"file_id": fid, "months": [{"year": 2026, "month": 10}]})
    check("A second simultaneous job is refused (409)", st2 == 409, str(st2))
    seen_progress = False
    for _ in range(240):
        j = json.loads(c.call("GET", "/api/job/" + jid)[1])
        seen_progress = seen_progress or bool(j["stage"] and j["stage"] != "Queued")
        if j["state"] not in ("queued", "running"):
            break
        time.sleep(0.5)
    check("Job finished as Partial (no set data) with progress reported", j["state"] == "partial" and seen_progress, j["state"])
    st, body = c.call("GET", "/api/download/%s?t=%s" % (jid, token), headers={})
    check("Download returns the verified .xlsx", st == 200 and body[:2] == b"PK", "%d bytes" % len(body))
    st, _ = c.call("GET", "/api/download/%s?i=5&t=%s" % (jid, token), headers={})
    check("Download of a non-existent output index is refused (404)", st == 404, str(st))
    outs = os.listdir(os.path.join(a.data_dir, "outputs"))

    # ---- cancellation of a RUNNING worker
    if xlsxwriter is None:
        check("Cancellation test (needs xlsxwriter)", False, "xlsxwriter not importable")
    else:
        make_input(big, a.big_visits)
        st, b = c.call("POST", "/api/upload?name=big.xlsx", raw=open(big, "rb").read(), headers={"X-CL-Token": token, "Origin": c.base})
        fid2 = json.loads(b)["file_id"]
        st, b = c.call("POST", "/api/generate", {"file_id": fid2, "months": [{"year": 2026, "month": 10}]})
        jid2 = json.loads(b)["job_id"]
        for _ in range(200):
            j = json.loads(c.call("GET", "/api/job/" + jid2)[1])
            if j["stage"] in ("Profile data quality", "Build eligible visits") or j["state"] != "running":
                break
            time.sleep(0.1)
        running_when_cancelled = j["state"] == "running"
        c.call("POST", "/api/cancel/" + jid2, {})
        for _ in range(240):
            j = json.loads(c.call("GET", "/api/job/" + jid2)[1])
            if j["state"] not in ("running", "cancelling", "queued"):
                break
            time.sleep(0.25)
        check("Running job was cancelled (worker stopped, state = cancelled)", running_when_cancelled and j["state"] == "cancelled", j["state"])
        new_outs = [f for f in os.listdir(os.path.join(a.data_dir, "outputs")) if f not in outs]
        check("Cancelled job published no workbook and left no partial file", not new_outs, str(new_outs))
        time.sleep(1.0)
        work = os.path.join(a.data_dir, "work")
        left = os.listdir(work) if os.path.isdir(work) else []
        check("Cancelled job's temporary files and half-built staging data were removed (only the earlier file's reusable stage remains)",
              not [f for f in left if fid2 in f or not f.startswith("stage_")], str(left))

    # ---- clean shutdown
    st, _ = c.call("POST", "/api/exit", {})
    check("Exit request accepted", st == 200)
    gone = False
    for _ in range(60):
        time.sleep(0.5)
        if c.call("GET", "/static/css/app.css", headers={})[0] == 0:
            gone = True
            break
    check("Server stopped listening after exit", gone)
    for _ in range(40):
        if not os.path.exists(info_path):
            break
        time.sleep(0.25)
    check("Instance lock file removed", not os.path.exists(info_path))
    if a.pid:
        alive = True
        for _ in range(40):
            if not pid_alive(a.pid):
                alive = False
                break
            time.sleep(0.5)
        check("Application process has exited (no orphan)", not alive)
        time.sleep(0.5)
        w = os.path.join(a.data_dir, "work")
        check("Staged patient data was deleted on exit", not os.path.isdir(w) or not os.listdir(w), str(os.listdir(w) if os.path.isdir(w) else ""))
    print("RESULT:", "ALL PASSED" if all(results) else "FAILURES")
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
