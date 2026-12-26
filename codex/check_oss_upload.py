"""Offline upload contract checks. No credentials, real media or network access."""
import io
import json
import traceback
import unittest
from unittest.mock import Mock, patch

import httpx

import fy_mcp as site


class UploadTests(unittest.TestCase):
    def setUp(self):
        self.data = b"movie01"
        self.offset = 0
        self.parts = []
        self.puts = []
        self.checks = 0
        self.finished = False
        self.storage = "oss"
        self.statuses = []
        self.lose_confirmation = False
        self.destination = "https://bucket.invalid/file"
        self.headers = {"Content-Type": "application/octet-stream"}

    def portal(self, req):
        self.assertEqual(req.url.host, "portal.invalid")
        self.assertEqual(req.headers.get("Authorization"), "Bearer mock-site-only")
        method, path = req.method, req.url.path
        body = json.loads(req.content) if method == "POST" else None
        if (method, path) == ("POST", "/uploads"):
            self.metadata = body
            job = {"id": "job", "chunk_size": 3, "offset": 0}
            if self.storage:
                job["storage"] = self.storage
            return httpx.Response(200, json=job, headers={"Set-Cookie": "session=site-only"})
        if (method, path) == ("GET", "/uploads/job"):
            self.checks += 1
            return httpx.Response(200, json={"offset": self.offset, "storage": self.storage})
        if (method, path) == ("POST", "/uploads/job/part"):
            self.assertEqual(body, {"offset": self.offset, "size": min(3, len(self.data) - self.offset)})
            self.parts.append(body)
            url = f"{self.destination}?signature=synthetic-{len(self.parts)}"
            return httpx.Response(200, json={"url": url, "headers": self.headers})
        if (method, path) == ("POST", "/uploads/job/confirm"):
            self.assertEqual(body, self.parts[-1])
            self.assertEqual(self.puts[-1], self.data[self.offset:self.offset + body["size"]])
            self.offset += body["size"]
            if self.lose_confirmation:
                self.lose_confirmation = False
                raise httpx.ReadTimeout("simulated lost response")
            return httpx.Response(200, json={"offset": self.offset})
        if (method, path) == ("PATCH", "/uploads/job"):
            self.assertIn(self.storage, (None, "local"), "OSS must never fall back to PATCH")
            self.assertEqual(req.headers["Upload-Offset"], str(self.offset))
            self.assertEqual(req.content, self.data[self.offset:self.offset + 3])
            self.offset += len(req.content)
            return httpx.Response(200, json={"offset": self.offset})
        self.assertEqual((method, path), ("POST", "/uploads/job/finish"))
        self.assertEqual(self.offset, len(self.data))
        self.finished = True
        return httpx.Response(200, json={"id": 25})

    def bucket(self, req):
        self.assertEqual(req.method, "PUT")
        self.assertEqual(req.url.host, "bucket.invalid")
        self.assertEqual(req.url.params["signature"], f"synthetic-{len(self.parts)}")
        self.assertNotIn("Authorization", req.headers)
        self.assertNotIn("Cookie", req.headers)
        self.assertEqual(req.headers["Content-Type"], self.headers["Content-Type"])
        self.assertEqual(req.headers["Content-Length"], str(self.parts[-1]["size"]))
        self.puts.append(req.content)
        code = self.statuses.pop(0) if self.statuses else 200
        if code == 0:
            raise httpx.ConnectError(str(req.url), request=req)
        return httpx.Response(code, text=str(req.url), headers={
            "Set-Cookie": "storage=unused", "Location": "https://other.invalid/"
        })

    def send(self, work=False):
        src = Mock(name="sample")
        src.name = "sample.mp4"
        src.stat.return_value.st_size = len(self.data)
        src.open.return_value = io.BytesIO(self.data)
        portal = httpx.Client(base_url="https://portal.invalid/", transport=httpx.MockTransport(self.portal),
                              headers={"Authorization": "Bearer mock-site-only"})
        make = httpx.Client
        with (patch.object(site, "local_path", return_value=src),
              patch.object(site, "client", return_value=portal),
              patch.object(httpx, "Client", side_effect=lambda **kw: make(
                  transport=httpx.MockTransport(self.bucket), **kw))):
            if work:
                return site.upload_work(src.name, "示例", [site.Source(id=9, usage="画面")])
            return site.upload_material(src.name, "video", "reference")

    def test_work_recovers_lost_confirmation_without_repeating_part(self):
        self.lose_confirmation = True
        with self.assertLogs("httpx", level="INFO") as logs:
            self.assertEqual(self.send(work=True), {"id": 25})
        self.assertNotIn("signature=", "".join(logs.output))
        self.assertEqual(self.checks, 1)
        self.assertEqual(self.puts, [b"mov", b"ie0", b"1"])
        self.assertEqual(self.metadata["sources"], [{"id": 9, "usage": "画面"}])

    def test_fresh_signature_after_expiry(self):
        self.statuses = [403]
        self.assertEqual(self.send(), {"id": 25})
        self.assertEqual(self.puts, [b"mov", b"mov", b"ie0", b"1"])
        self.assertEqual(self.metadata["consent"], "reference")

    def test_redirect_rejected(self):
        self.statuses = [307]
        with self.assertRaises(ValueError) as failure:
            self.send()
        self.assertNotIn("signature=", str(failure.exception))
        self.assertEqual(self.offset, 0)
        self.assertFalse(self.finished)

    def test_timeout_redacted(self):
        self.statuses = [0, 0]
        with self.assertRaises(httpx.TransportError) as failure:
            self.send()
        self.assertNotIn("signature=", "".join(traceback.format_exception(failure.exception)))
        self.assertFalse(self.finished)

    def test_invalid_target_or_header(self):
        for dest in ("http://bucket.invalid/", "https://portal.invalid/", "https://name@bucket.invalid/"):
            self.destination = dest
            with self.assertRaises(ValueError):
                self.send()
        self.destination = "https://bucket.invalid/file"
        self.headers["Authorization"] = "Bearer unexpected"
        with self.assertRaises(ValueError):
            self.send()
        self.assertFalse(self.puts)

    def test_legacy_local_patch(self):
        self.storage = None
        self.assertEqual(self.send(), {"id": 25})
        self.assertFalse(self.puts)


if __name__ == "__main__":
    unittest.main()
