import os, re, resource, sys, tempfile, unittest, zipfile, subprocess, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from datetime import timedelta
from helpers import *
from app.services.generate import generate


class LargeWorkbook(unittest.TestCase):
    def test_large_synthetic_workbook_end_to_end(self):
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "scripts"))
        import smoke_http
        d = tempfile.mkdtemp(); src = os.path.join(d, "big.xlsx"); out = os.path.join(d, "o.xlsx")
        smoke_http.make_input(src, 40000)                                   # 240,000 raw rows, 40,000 visits
        t = time.time()
        res = generate(src, out, 2026, 10, work_dir=d)
        self.assertEqual(res.status, "partial", res.message)
        self.assertTrue(all(ok for _n, ok, _d in res.verification))
        self.assertEqual(res.analysis.total_visits, 40000)
        peak_mb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024
        print("\nlarge run: %.0fs, peak %d MB, output %.1f MB" % (time.time() - t, peak_mb, os.path.getsize(out) / 1e6))
        self.assertLess(peak_mb, 1500)


@unittest.skipUnless(os.environ.get("CLVCR_RUN_SMOKE") == "1", "slow: set CLVCR_RUN_SMOKE=1")
class LaunchAndShutdown(unittest.TestCase):
    def test_launch_background_job_cancel_and_clean_shutdown(self):
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        env = dict(os.environ, CLVCR_DATA_DIR=tempfile.mkdtemp())
        app = subprocess.Popen([sys.executable, "run_app.py"], cwd=root, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            r = subprocess.run([sys.executable, "scripts/smoke_http.py", "--data-dir", env["CLVCR_DATA_DIR"], "--pid", str(app.pid)],
                               cwd=root, capture_output=True, text=True, timeout=240)
            self.assertEqual(r.returncode, 0, r.stdout[-2000:])
            app.wait(timeout=20)
        finally:
            if app.poll() is None:
                app.kill()


if __name__ == "__main__":
    unittest.main()
