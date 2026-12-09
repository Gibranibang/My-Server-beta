import json
import sys
import unittest
from pathlib import Path
from unittest import mock

BETA_DIR = Path(__file__).resolve().parent.parent
if str(BETA_DIR) not in sys.path:
    sys.path.insert(0, str(BETA_DIR))

import myserver_core_service as core


class TestPhase45DesktopEcosystem(unittest.TestCase):
    def test_desktop_identity_includes_known_ips_and_channel(self):
        ident = core._get_desktop_device_identity()
        self.assertTrue(ident["device_id"].startswith("desktop-"))
        self.assertEqual(ident["channel"], "desktop_agent")
        self.assertIsInstance(ident["known_ips"], list)

    def test_generate_autologin_js_injects_desktop_device_id(self):
        js = core.generate_autologin_js("admin", "secret", access_token="tok123")
        self.assertIn("myserver_desktop_device_id", js)
        self.assertIn("desktop-", js)

    def test_sse_handles_open_explorer_revoked_and_acl_changed(self):
        srv = {"id": "srv_1", "name": "Zima"}
        local_id = core._get_desktop_device_identity()["device_id"]

        with mock.patch.object(
            core.config_manager,
            "get_server_smb_source_config",
            return_value={"username": "admin", "source": "backend"},
        ), mock.patch.object(
            core.smb_mount_manager, "clear_smb_share_cache"
        ) as clear_smb, mock.patch.object(
            core.config_manager, "save_server_smb_source_config"
        ) as save_smb:
            # 1. desktop_open_explorer rejects path traversal
            bad = core._process_backend_sse_event(
                "desktop_open_explorer",
                json.dumps({"username": "admin", "device_id": local_id, "relative_path": "../etc/passwd"}),
                srv,
            )
            self.assertFalse(bad)

            # 2. desktop_open_explorer accepts valid relative path
            ok_open = core._process_backend_sse_event(
                "desktop_open_explorer",
                json.dumps({"username": "admin", "device_id": local_id, "relative_path": "DATA/Docs/a.txt", "is_dir": False}),
                srv,
            )
            self.assertTrue(ok_open)

            # 3. acl_changed clears SMB share cache
            ok_acl = core._process_backend_sse_event(
                "acl_changed",
                json.dumps({"username": "admin", "allowed_disks": ["DATA"]}),
                srv,
            )
            self.assertTrue(ok_acl)
            self.assertGreaterEqual(clear_smb.call_count, 1)

            # 4. device_revoked for this device clears token + SMB cache
            ok_rev = core._process_backend_sse_event(
                "device_revoked",
                json.dumps({"device_id": local_id, "username": "admin"}),
                srv,
            )
            self.assertTrue(ok_rev)
            save_smb.assert_called_once()

    def test_open_local_path_safely_blocks_exe_auto_exec(self):
        with mock.patch.object(core.sys, "platform", "win32"), \
             mock.patch.object(core.os, "startfile", create=True) as m_start, \
             mock.patch.object(core.subprocess, "Popen") as m_popen:
            self.assertTrue(core._open_local_path_safely("Z:\\Docs\\report.pdf", is_dir=False))
            m_start.assert_called_once_with("Z:\\Docs\\report.pdf")
            m_popen.assert_not_called()

            m_start.reset_mock()
            self.assertTrue(core._open_local_path_safely("Z:\\Tools\\setup.exe", is_dir=False))
            m_start.assert_not_called()
            m_popen.assert_called_once_with(["explorer.exe", "/select,Z:\\Tools\\setup.exe"])

    def test_remote_open_file_via_http_downloads_and_opens(self):
        import io
        import tempfile

        class _FakeResp(io.BytesIO):
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False

        with tempfile.TemporaryDirectory() as td:
            with mock.patch.dict(core.os.environ, {"LOCALAPPDATA": td}), \
                 mock.patch.object(core.urllib.request, "urlopen", return_value=_FakeResp(b"hello-pdf")), \
                 mock.patch.object(core, "_open_local_path_safely") as m_open, \
                 mock.patch.object(core, "_show_transfer_toast"):
                ok = core._remote_open_file_via_http("https://myserver.example", "jwt-tok", "Docs/test.pdf", "desktop-1")
                self.assertTrue(ok)
                m_open.assert_called_once()
                opened_path = m_open.call_args[0][0]
                self.assertTrue(opened_path.endswith("test.pdf"))
                self.assertEqual(Path(opened_path).read_bytes(), b"hello-pdf")


if __name__ == "__main__":
    unittest.main()
