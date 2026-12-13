import json
import logging
import os
import sys
import tempfile
import unittest
from unittest import mock

BETA_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BETA_DIR not in sys.path:
    sys.path.insert(0, BETA_DIR)

import config_manager
import logger_manager


class DriveCDataDirTests(unittest.TestCase):
    def setUp(self):
        self._old_override = os.environ.get("MYSERVER_DATA_DIR")
        config_manager._MIGRATED_DATA_DIRS.clear()
        config_manager._config_mem_cache = None

    def tearDown(self):
        if self._old_override is None:
            os.environ.pop("MYSERVER_DATA_DIR", None)
        else:
            os.environ["MYSERVER_DATA_DIR"] = self._old_override
        config_manager._MIGRATED_DATA_DIRS.clear()
        config_manager._config_mem_cache = None

    def test_save_and_migrate_from_install_dir_to_writable_data_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            install_dir = os.path.join(tmp, "ProgramFilesApp")
            data_dir = os.path.join(tmp, "LocalAppDataMyServer")
            os.makedirs(install_dir, exist_ok=True)
            with open(os.path.join(install_dir, "config.json"), "w", encoding="utf-8") as f:
                json.dump({"active_server_id": "srv_legacy", "servers": []}, f)

            os.environ["MYSERVER_DATA_DIR"] = data_dir
            with mock.patch.object(config_manager, "get_base_dir", return_value=install_dir):
                resolved = config_manager.get_data_dir()
                self.assertEqual(os.path.abspath(resolved), os.path.abspath(data_dir))
                migrated_cfg = config_manager.load_or_create_config()
                self.assertEqual(migrated_cfg.get("active_server_id"), "srv_legacy")
                self.assertTrue(os.path.exists(os.path.join(data_dir, "config.json")))

                migrated_cfg["active_server_id"] = "srv_new"
                config_manager.save_config(migrated_cfg)
                reloaded = config_manager.load_or_create_config()
                self.assertEqual(reloaded.get("active_server_id"), "srv_new")

                with open(os.path.join(install_dir, "config.json"), "r", encoding="utf-8") as f:
                    orig = json.load(f)
                self.assertEqual(orig.get("active_server_id"), "srv_legacy")

    def test_custom_log_directory_on_another_partition_is_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = os.path.join(tmp, "LocalAppDataMyServer")
            custom_logs = os.path.join(tmp, "OtherPartitionD", "MyServerLogs")
            os.makedirs(data_dir, exist_ok=True)
            os.makedirs(custom_logs, exist_ok=True)
            os.environ["MYSERVER_DATA_DIR"] = data_dir

            res = logger_manager.set_configured_log_dir(custom_logs)
            self.assertTrue(res.get("success"), res)
            self.assertEqual(os.path.abspath(logger_manager.get_configured_log_dir()), os.path.abspath(custom_logs))
            self.assertTrue(os.path.exists(os.path.join(data_dir, "config.json")))

            logger_manager.log_info("Drive C custom log partition test", module="Test")
            self.assertTrue(os.path.exists(os.path.join(custom_logs, "myserver.log")))

            res_reset = logger_manager.reset_log_dir_to_default()
            self.assertTrue(res_reset.get("success"), res_reset)
            self.assertEqual(
                os.path.abspath(logger_manager.get_configured_log_dir()),
                os.path.abspath(os.path.join(data_dir, "logs")),
            )


if __name__ == "__main__":
    unittest.main()
