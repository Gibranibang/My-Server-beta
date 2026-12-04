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


if __name__ == "__main__":
    unittest.main()
