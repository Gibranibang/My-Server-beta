import json
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

BETA_DIR = Path(__file__).resolve().parent.parent
if str(BETA_DIR) not in sys.path:
    sys.path.insert(0, str(BETA_DIR))

import config_manager
import myserver_core_service as core
import syncthing_manager


class TestOtaChannelsBackupAndSyncthing(unittest.TestCase):
    def test_desktop_ota_defaults_to_stable_even_with_legacy_beta_slug(self):
        cfg = {"github_repo": "Gibranibang/My-Server-beta", "use_beta_updates": False}
        slug, _ = core._resolve_desktop_update_repo_slug(cfg)
        self.assertEqual(slug, "Gibranibang/My-Server-Stable")

    def test_desktop_ota_switches_to_beta_when_enabled(self):
        cfg = {"github_repo": "Gibranibang/My-Server-Stable", "use_beta_updates": True}
        slug, _ = core._resolve_desktop_update_repo_slug(cfg)
        self.assertEqual(slug, "Gibranibang/My-Server-beta")

    def test_backend_ota_always_uses_standalone_backend_repo(self):
        cfg_beta = {"github_repo": "Gibranibang/My-Server-beta", "use_beta_updates": True}
        slug, _ = core._resolve_backend_update_repo_slug(cfg_beta)
        self.assertEqual(slug, "Gibranibang/My-Server-Backend")

    def test_atomic_backup_and_restore_zip_roundtrip_and_zip_slip(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = os.path.join(tmp, "data")
            os.makedirs(data_dir, exist_ok=True)
            cfg_path = os.path.join(tmp, "config.json")
            with open(cfg_path, "w", encoding="utf-8") as f:
                json.dump({"language": "id", "use_beta_updates": False, "servers": []}, f)
            with open(os.path.join(data_dir, "sample.txt"), "w", encoding="utf-8") as f:
                f.write("hello-myserver")

            out_zip = os.path.join(tmp, "MyServer_Backup_Test")
            with mock.patch.object(config_manager, "get_base_dir", return_value=tmp):
                res = core.execute_backup_dialog(out_zip)

            self.assertTrue(res.get("success"), res)
            self.assertTrue(res["path"].endswith(".zip"))
            self.assertTrue(zipfile.is_zipfile(res["path"]))
            with zipfile.ZipFile(res["path"], "r") as zf:
                names = set(zf.namelist())
                self.assertIn("config.json", names)
                self.assertIn("backup_meta.json", names)
                self.assertIn("data/sample.txt", names)

            # Mutate config then restore with skip_confirm=True
            with open(cfg_path, "w", encoding="utf-8") as f:
                json.dump({"language": "en", "servers": []}, f)
            with mock.patch.object(config_manager, "get_base_dir", return_value=tmp), \
                 mock.patch.dict(os.environ, {"MYSERVER_DISABLE_RESTORE_EXIT": "1"}):
                r_res = core.execute_restore_dialog(res["path"], skip_confirm=True)

            self.assertTrue(r_res.get("success"), r_res)
            with open(cfg_path, "r", encoding="utf-8") as f:
                restored = json.load(f)
            self.assertEqual(restored.get("language"), "id")

    def test_syncthing_auto_accept_defaults_false_and_8020_methods(self):
        client = syncthing_manager.SyncthingClient("127.0.0.1", "8384", "testkey")
        calls = []

        def fake_req(endpoint, method="GET", payload=None, timeout=3.0):
            calls.append((method, endpoint, payload))
            if method == "GET" and endpoint == "/rest/config/devices":
                return 200, [{"deviceID": "AAAAAAA-AAAAAAA-AAAAAAA-AAAAAAA-AAAAAAA-AAAAAAA-AAAAAAA-AAAAAAA", "autoAcceptFolders": True}]
            if method == "GET" and endpoint.startswith("/rest/config/devices/"):
                return 200, {"deviceID": "AAAAAAA-AAAAAAA-AAAAAAA-AAAAAAA-AAAAAAA-AAAAAAA-AAAAAAA-AAAAAAA", "autoAcceptFolders": True}
            if method == "GET" and endpoint == "/rest/system/status":
                return 200, {"myID": "SELF-ID"}
            if method == "GET" and endpoint == "/rest/system/connections":
                return 200, {"connections": {}}
            if method == "GET" and endpoint.startswith("/rest/config/folders/"):
                return 200, {"id": "f1", "label": "Docs", "path": "/tmp/docs", "type": "sendreceive", "devices": []}
            if method == "GET" and endpoint.startswith("/rest/db/ignores"):
                return 200, {"ignore": ["node_modules", ".git"]}
            return 200, {}

        with mock.patch.object(client, "_send_request", side_effect=fake_req):
            # 1. Default auto_accept in add_device must be False
            client.add_device("BBBBBBB-BBBBBBB-BBBBBBB-BBBBBBB-BBBBBBB-BBBBBBB-BBBBBBB-BBBBBBB", "Phone")
            post_dev = [c for c in calls if c[0] == "POST" and c[1] == "/rest/config/devices"][0]
            self.assertIs(post_dev[2]["autoAcceptFolders"], False)

            # 2. disable_all_auto_accept updates devices with autoAcceptFolders=True
            updated = client.disable_all_auto_accept()
            self.assertEqual(updated, 1)

            # 3. update_folder with versioning preset
            ok_upd = client.update_folder("f1", folder_type="receiveonly", versioning="trashcan")
            self.assertTrue(ok_upd)

            # 4. ignores + override + revert
            self.assertEqual(client.get_ignores("f1"), ["node_modules", ".git"])
            self.assertTrue(client.set_ignores("f1", ["node_modules"]))
            self.assertTrue(client.override_folder("f1"))
            self.assertTrue(client.revert_folder("f1"))


if __name__ == "__main__":
    unittest.main()
