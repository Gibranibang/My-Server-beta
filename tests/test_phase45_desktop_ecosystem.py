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
             mock.patch.object(core.subprocess, "Popen") as m_popen, \
             mock.patch.object(core, "_show_transfer_toast"):
            self.assertTrue(core._open_local_path_safely("Z:\\Docs\\report.pdf", is_dir=False))
            m_start.assert_called_once_with("Z:\\Docs\\report.pdf")
            m_popen.assert_not_called()

            for unsafe in ("Z:\\Tools\\setup.exe", "Z:\\Links\\bad.url", "Z:\\Docs\\macro.docm", "Z:\\Misc\\unknown.xyz"):
                m_start.reset_mock()
                m_popen.reset_mock()
                self.assertTrue(core._open_local_path_safely(unsafe, is_dir=False))
                m_start.assert_not_called()
                m_popen.assert_called_once_with(["explorer.exe", f"/select,{unsafe}"])

    def test_remote_open_cache_ttl_lru_and_account_wipe(self):
        import os
        import tempfile
        import time

        with tempfile.TemporaryDirectory() as td:
            with mock.patch.dict(core.os.environ, {"LOCALAPPDATA": td}):
                acct_dir = core._get_remote_open_account_dir("srv1", "alice")
                sub = Path(acct_dir) / "abc123"
                sub.mkdir(parents=True, exist_ok=True)
                f_old = sub / "old.pdf"
                f_mid = sub / "mid.pdf"
                f_new = sub / "new.pdf"
                f_old.write_bytes(b"a" * 100)
                f_mid.write_bytes(b"b" * 100)
                f_new.write_bytes(b"c" * 100)
                now = time.time()
                os.utime(f_old, (now - 90000, now - 90000))  # > 24h
                os.utime(f_mid, (now - 100, now - 100))
                os.utime(f_new, (now - 10, now - 10))

                # Prune with 24h TTL and 150-byte quota: removes f_old (TTL) and f_mid (LRU)
                core._prune_remote_open_cache(max_age_sec=86400, max_total_bytes=150)
                self.assertFalse(f_old.exists())
                self.assertFalse(f_mid.exists())
                self.assertTrue(f_new.exists())

                # Account wipe removes remaining files & empty dirs
                core._wipe_remote_open_account_cache("srv1", "alice")
                self.assertFalse(f_new.exists())
                self.assertFalse(Path(acct_dir).exists())

    def test_remote_open_file_via_http_downloads_and_opens(self):
        import io
        import tempfile

        class _FakeResp(io.BytesIO):
            headers = {}
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False

        with tempfile.TemporaryDirectory() as td:
            with mock.patch.dict(core.os.environ, {"LOCALAPPDATA": td}), \
                 mock.patch.object(core, "_resolve_backend_bearer_token_for_url", return_value="jwt-fresh"), \
                 mock.patch.object(core.urllib.request, "urlopen", return_value=_FakeResp(b"hello-pdf")), \
                 mock.patch.object(core, "_open_local_path_safely") as m_open, \
                 mock.patch.object(core, "_show_transfer_toast"):
                ok = core._remote_open_file_via_http("https://myserver.example", "jwt-tok", "Docs/test.pdf", "desktop-1", "srv1", "alice")
                self.assertTrue(ok)
                m_open.assert_called_once()
                opened_path = m_open.call_args[0][0]
                self.assertTrue(opened_path.endswith("test.pdf"))
                self.assertEqual(Path(opened_path).read_bytes(), b"hello-pdf")

    def test_build_video_player_cmd_and_wan_stream_resume(self):
        self.assertEqual(
            core._build_video_player_cmd("vlc", "vlc.exe", "https://ex/v.mp4", 95),
            ["vlc.exe", "--start-time=95", "https://ex/v.mp4"],
        )
        self.assertEqual(
            core._build_video_player_cmd("mpv", "mpv.exe", "https://ex/v.mp4", 95),
            ["mpv.exe", "--start=95", "https://ex/v.mp4"],
        )
        self.assertEqual(
            core._build_video_player_cmd("potplayer", "pot.exe", "https://ex/v.mp4", 95),
            ["pot.exe", "https://ex/v.mp4", "/seek=00:01:35"],
        )
        self.assertEqual(
            core._build_video_player_cmd("mpc", "mpc.exe", "https://ex/v.mp4", 95),
            ["mpc.exe", "https://ex/v.mp4", "/start", "95000"],
        )


if __name__ == "__main__":
    unittest.main()
