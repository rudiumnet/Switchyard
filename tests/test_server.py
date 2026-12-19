import io, json, threading, time, unittest, urllib.error, urllib.request

from PIL import Image

from switchyard.server import UCServer
from .helpers import service


class ServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.svc = service()
        cls.srv = UCServer(("127.0.0.1", 0), cls.svc)
        cls.srv.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown(); cls.srv.server_close()

    def call(self, method, path, body=None, raw=None, token=None, host=None):
        h = {"X-Switchyard-Token": self.srv.token if token is None else token}
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        if body is not None:
            h["Content-Type"] = "application/json"
        req = urllib.request.Request(f"http://127.0.0.1:{self.srv.port}/api/{path}", data=data, method=method, headers=h)
        if host:
            req.add_header("Host", host)
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def test_auth_and_host_checks(self):
        self.assertEqual(self.call("GET", "status", token="wrong")[0], 401)
        self.assertEqual(self.call("GET", "status", host="evil.example")[0], 403)
        req = urllib.request.Request(f"http://127.0.0.1:{self.srv.port}/")
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req)
        self.assertEqual(cm.exception.code, 403)

    def test_upload_convert_download_flow(self):
        b = io.BytesIO(); Image.new("RGBA", (40, 30), (9, 9, 9, 200)).save(b, "PNG")
        st, r = self.call("POST", "upload?name=..%2F..%2Fevil.png", raw=b.getvalue())
        self.assertEqual(st, 200); up = json.loads(r)
        self.assertEqual(up["name"], "evil.png")
        self.assertNotIn("path", up)
        st, r = self.call("POST", "targets", {"file_id": up["file_id"], "format": "png"})
        self.assertIn("jpg", [t["id"] for t in json.loads(r)["targets"]])
        st, r = self.call("POST", "convert", {"file_id": up["file_id"], "format": "png", "target": "jpg", "options": {"quality": 60}})
        self.assertEqual(st, 202); job = json.loads(r)
        for _ in range(100):
            j = json.loads(self.call("GET", "jobs/" + job["id"])[1])
            if j["status"] in ("done", "failed"):
                break
            time.sleep(0.1)
        self.assertEqual(j["status"], "done", j)
        st, data = self.call("GET", f"jobs/{job['id']}/download")
        self.assertEqual((st, data[:3]), (200, b"\xff\xd8\xff"))

    def test_impossible_route_is_rejected_immediately(self):
        b = io.BytesIO(); Image.new("RGB", (4, 4)).save(b, "PNG")
        up = json.loads(self.call("POST", "upload?name=a.png", raw=b.getvalue())[1])
        st, r = self.call("POST", "convert", {"file_id": up["file_id"], "format": "png", "target": "docx"})
        self.assertEqual(st, 400)
        self.assertIn("No conversion route", json.loads(r)["error"])

    def test_invalid_file_ids_are_rejected(self):
        for bad in ("../../etc", "zz", ""):
            st, r = self.call("POST", "inspect", {"file_id": bad})
            self.assertEqual(st, 400)

    def test_formats_endpoint_exposes_computed_support(self):
        j = json.loads(self.call("GET", "formats")[1])
        self.assertEqual(len(j["formats"]), 146)
        png = next(f for f in j["formats"] if f["id"] == "png")
        self.assertTrue(png["support"]["recognized"] and png["support"]["readable"] and png["support"]["writable"])
        raw = next(f for f in j["formats"] if f["id"] == "raw")
        self.assertFalse(raw["support"]["readable"])      # recognized, but no engine converts it yet
        self.assertTrue(raw["support"]["recognized"])


if __name__ == "__main__":
    unittest.main()
