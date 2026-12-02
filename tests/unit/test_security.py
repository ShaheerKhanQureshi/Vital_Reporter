import os, sys, json, threading, tempfile, unittest, urllib.request, urllib.error
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["CLVCR_DATA_DIR"] = tempfile.mkdtemp()
from helpers import *
from app.security.guard import Guard, safe_filename, within, validate_xlsx_magic
from app.server import create_server
from app.excel.reader import WorkbookError, open_zip
import zipfile


class GuardUnits(unittest.TestCase):
    def test_filename_sanitised(self):
        self.assertEqual(safe_filename("../../etc/passwd.xlsx"), "passwd.xlsx")
        self.assertEqual(safe_filename("C:\\x\\y\\data<>.xlsx"), "data__.xlsx")

    def test_within(self):
        d = tempfile.mkdtemp()
        self.assertTrue(within(d, os.path.join(d, "a.txt")))
        self.assertFalse(within(d, os.path.join(d, "..", "x")))

    def test_host_and_origin(self):
        g = Guard(5000)
        self.assertTrue(g.host_ok("127.0.0.1:5000"))
        self.assertFalse(g.host_ok("evil.com"))
        self.assertFalse(g.host_ok("127.0.0.1:5001"))
        self.assertTrue(g.origin_ok("http://127.0.0.1:5000", None))
        self.assertFalse(g.origin_ok("http://evil.com", None))
        self.assertFalse(g.origin_ok(None, None))

    def test_zip_bomb_rejected(self):
        d = tempfile.mkdtemp(); p = os.path.join(d, "bomb.xlsx")
        with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("xl/workbook.xml", "<x/>")
            z.writestr("xl/worksheets/sheet1.xml", b"0" * (200 * 1024 * 1024))
        with self.assertRaises(WorkbookError):
            open_zip(p)

    def test_macro_workbook_rejected(self):
        d = tempfile.mkdtemp(); p = os.path.join(d, "m.xlsx")
        with zipfile.ZipFile(p, "w") as z:
            z.writestr("xl/workbook.xml", "<x/>")
            z.writestr("xl/vbaProject.bin", b"x")
        self.assertIn("macros", validate_xlsx_magic(p))


class ServerApi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd, cls.state, cls.port = create_server()
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.base = "http://127.0.0.1:%d" % cls.port

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()

    def call(self, method, path, body=None, headers=None, raw=None):
        h = {"X-CL-Token": self.state.guard.token, "Origin": self.base, "Content-Type": "application/json"}
        if headers is not None:
            h = headers
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        try:
            r = urllib.request.urlopen(urllib.request.Request(self.base + path, data=data, method=method, headers=h))
            return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def test_server_bound_to_loopback(self):
        self.assertEqual(self.httpd.server_address[0], "127.0.0.1")

    def test_token_required(self):
        self.assertEqual(self.call("GET", "/api/settings", headers={})[0], 403)
        self.assertEqual(self.call("GET", "/api/settings")[0], 200)

    def test_cross_origin_post_rejected(self):
        self.assertEqual(self.call("POST", "/api/clear", {}, headers={"X-CL-Token": self.state.guard.token, "Origin": "http://evil.example"})[0], 403)

    def test_static_traversal_blocked(self):
        self.assertEqual(self.call("GET", "/static/../app/config.py", headers={})[0], 404)
        self.assertEqual(self.call("GET", "/static/%2e%2e/app/config.py", headers={})[0], 404)

    def test_page_has_no_external_resources_and_csp(self):
        r = urllib.request.urlopen(self.base + "/")
        html = r.read().decode()
        self.assertIn("default-src 'self'", r.headers["Content-Security-Policy"])
        self.assertNotIn("http://", html.replace("http://www.w3.org", ""))
        self.assertNotIn("https://", html)

    def test_upload_validation_and_full_job(self):
        import time
        h = {"X-CL-Token": self.state.guard.token, "Origin": self.base}
        self.assertEqual(self.call("POST", "/api/upload?name=a.csv", raw=b"x", headers=h)[0], 400)
        self.assertEqual(self.call("POST", "/api/upload?name=a.xlsx", raw=b"not an xlsx", headers=h)[0], 400)
        d = tempfile.mkdtemp(); src = os.path.join(d, "a.xlsx")
        make_workbook(src, [("Raw", visit_rows([0, 100, 200, 300, 400, 500, 600], 600), "visible")])
        st, b = self.call("POST", "/api/upload?name=a.xlsx", raw=open(src, "rb").read(), headers=h)
        self.assertEqual(st, 200)
        fid = json.loads(b)["file_id"]
        st, b = self.call("POST", "/api/generate", {"file_id": fid, "year": 2026, "month": 10})
        self.assertEqual(st, 200)
        jid = json.loads(b)["job_id"]
        for _ in range(100):
            j = json.loads(self.call("GET", "/api/job/" + jid)[1])
            if j["state"] not in ("queued", "running"):
                break
            time.sleep(0.2)
        self.assertEqual(j["state"], "partial")
        self.assertNotIn("900000001", json.dumps(j))             # aggregate statistics only, no patient rows in the browser payload
        st, body = self.call("GET", "/api/download/%s?t=%s" % (jid, self.state.guard.token), headers={})
        self.assertEqual((st, body[:2]), (200, b"PK"))


if __name__ == "__main__":
    unittest.main()
