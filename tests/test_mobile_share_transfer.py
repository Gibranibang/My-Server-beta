import json
import os
import sys
import tempfile
import threading
import time
import unittest

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import clipboard_sync_manager
from http_transfer_manager import HttpTransferManager


class TestMobileShareTransferAndClipboardRestore(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.calls = []
        self.toasts = []
        self.chunks_received = []
        self.block_chunk = threading.Event()
        self.chunk_started = threading.Event()
        self.pause_on_chunk = False

        def fake_http(method, url, headers=None, body_bytes=None, timeout=20.0):
            self.calls.append((method, url))
            if url.endswith("/api/v1/mobile-share/init"):
                payload = json.loads((body_bytes or b"{}").decode("utf-8"))
                self.init_payload = payload
                return 200, {"status": "ok", "transfer_id": "tid1234567890", "chunk_size": 256 * 1024}
            if "/api/v1/mobile-share/chunk/" in url:
                self.chunk_started.set()
                if self.pause_on_chunk:
                    self.block_chunk.wait(timeout=5.0)
                self.chunks_received.append(body_bytes or b"")
                return 200, {"status": "ok"}
            if "/api/v1/mobile-share/complete/" in url:
                self.complete_payload = json.loads((body_bytes or b"{}").decode("utf-8"))
                return 200, {"status": "ok", "item": {"id": "tid1234567890"}}
            return 404, {}

        self.mgr = HttpTransferManager(
            get_backend_session_fn=lambda sid="": ("srv1", "TestSrv", "http://127.0.0.1:8080", "tok"),
            on_toast_fn=lambda title, body, lvl="info": self.toasts.append((title, body, lvl)),
        )
        self.mgr._http_request = fake_http

    def tearDown(self):
        self.block_chunk.set()
        self.tmpdir.cleanup()

    def test_clipboard_restored_to_25mb_and_decoupled(self):
        self.assertEqual(clipboard_sync_manager._MAX_IMAGE_BYTES, 25 * 1024 * 1024)
        self.assertFalse(hasattr(clipboard_sync_manager, "push_file_or_folder_to_mobile"))

    def test_dispatch_mobile_share_single_file(self):
        fp = os.path.join(self.tmpdir.name, "report.pdf")
        with open(fp, "wb") as fh:
            fh.write(b"X" * (600 * 1024))  # 600 KB

        res = self.mgr.dispatch_mobile_share(fp, device_name="MyPC", device_id="desktop-1")
        self.assertTrue(res["success"])
        self.assertEqual(res["ui_action"], "open_transfer_window")
        self.assertEqual(res["mode"], "progress")
        self.assertEqual(res["dest_display"], "Share to Mobile")

        final = self.mgr.wait_for_job(res["job_id"], timeout=5.0)
        self.assertIsNotNone(final)
        self.assertEqual(final["status"], "completed")
        self.assertEqual(final["completed_files"], 1)
        self.assertFalse(self.init_payload["is_folder_archive"])
        self.assertEqual(self.init_payload["original_name"], "report.pdf")
        self.assertEqual(self.complete_payload["total_chunks"], 3)  # 600 KB / 256 KB
        self.assertTrue(all(u.startswith("http://127.0.0.1:8080/api/v1/mobile-share/") for _, u in self.calls))
        self.assertTrue(any(t[0] == "Sent to Mobile" for t in self.toasts))

    def test_dispatch_mobile_share_folder_zips_and_cleans_up(self):
        folder = os.path.join(self.tmpdir.name, "PhotosBatch")
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, "a.txt"), "wb") as fh:
            fh.write(b"hello world")
        with open(os.path.join(folder, "b.txt"), "wb") as fh:
            fh.write(b"second file")

        res = self.mgr.dispatch_mobile_share(folder, device_name="MyPC", device_id="desktop-1")
        self.assertTrue(res["success"])
        final = self.mgr.wait_for_job(res["job_id"], timeout=5.0)
        self.assertEqual(final["status"], "completed")
        self.assertTrue(self.init_payload["is_folder_archive"])
        self.assertEqual(self.init_payload["filename"], "PhotosBatch.zip")
        self.assertEqual(self.init_payload["original_name"], "PhotosBatch")

    def test_dispatch_mobile_share_cancel_mid_transfer(self):
        fp = os.path.join(self.tmpdir.name, "big.bin")
        with open(fp, "wb") as fh:
            fh.write(b"Z" * (600 * 1024))
        self.pause_on_chunk = True

        res = self.mgr.dispatch_mobile_share(fp, device_name="MyPC", device_id="desktop-1")
        self.assertTrue(self.chunk_started.wait(timeout=3.0))
        self.mgr.cancel_job(res["job_id"])
        self.block_chunk.set()
        final = self.mgr.wait_for_job(res["job_id"], timeout=5.0)
        self.assertEqual(final["status"], "cancelled")


if __name__ == "__main__":
    unittest.main()
