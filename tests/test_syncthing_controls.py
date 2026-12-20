import unittest
from unittest import mock

import syncthing_manager


class TestSyncthingControlsV4101(unittest.TestCase):
    def _make_client(self):
        return syncthing_manager.SyncthingClient("127.0.0.1", "8384", "test-api-key")

    def test_set_device_paused_updates_config_and_falls_back(self):
        client = self._make_client()
        dev_id = "AAAAAAA-BBBBBBB-CCCCCCC-DDDDDDD-EEEEEEE-FFFFFFF-GGGGGGG-HHHHHHH"
        put_payloads = []

        def fake_req(endpoint, method="GET", payload=None, timeout=5.0):
            if method == "GET" and endpoint.startswith("/rest/config/devices/"):
                return 200, {"deviceID": dev_id, "name": "Laptop", "paused": False}
            if method == "PUT" and endpoint.startswith("/rest/config/devices/"):
                put_payloads.append(payload)
                return 200, {}
            return 404, {}

        with mock.patch.object(client, "_send_request", side_effect=fake_req):
            ok = client.set_device_paused(dev_id, True)

        self.assertTrue(ok)
        self.assertEqual(len(put_payloads), 1)
        self.assertTrue(put_payloads[0]["paused"])

    def test_update_device_sets_compression_limits_introducer_and_addresses(self):
        client = self._make_client()
        dev_id = "AAAAAAA-BBBBBBB-CCCCCCC-DDDDDDD-EEEEEEE-FFFFFFF-GGGGGGG-HHHHHHH"
        put_payloads = []

        def fake_req(endpoint, method="GET", payload=None, timeout=5.0):
            if method == "GET":
                return 200, {"deviceID": dev_id, "name": "Old", "paused": False, "addresses": ["dynamic"]}
            if method == "PUT":
                put_payloads.append(payload)
                return 204, {}
            return 404, {}

        with mock.patch.object(client, "_send_request", side_effect=fake_req):
            ok = client.update_device(
                dev_id,
                name="Workstation",
                paused=True,
                auto_accept=False,
                introducer=True,
                compression="always",
                max_recv_kbps=2048,
                max_send_kbps=1024,
                addresses="tcp://10.144.0.5:22000, dynamic",
            )

        self.assertTrue(ok)
        body = put_payloads[0]
        self.assertEqual(body["name"], "Workstation")
        self.assertTrue(body["paused"])
        self.assertFalse(body["autoAcceptFolders"])
        self.assertTrue(body["introducer"])
        self.assertEqual(body["compression"], "always")
        self.assertEqual(body["maxRecvKbps"], 2048)
        self.assertEqual(body["maxSendKbps"], 1024)
        self.assertEqual(body["addresses"], ["tcp://10.144.0.5:22000", "dynamic"])

    def test_update_folder_supports_ignore_perms_watcher_rescan_ignore_delete_and_order(self):
        client = self._make_client()
        put_payloads = []

        def fake_req(endpoint, method="GET", payload=None, timeout=5.0):
            if method == "GET" and endpoint == "/rest/config/folders/docs-1":
                return 200, {"id": "docs-1", "label": "Docs", "ignorePerms": True, "fsWatcherEnabled": True}
            if method == "PUT" and endpoint == "/rest/config/folders/docs-1":
                put_payloads.append(payload)
                return 200, {}
            return 404, {}

        with mock.patch.object(client, "_send_request", side_effect=fake_req):
            ok = client.update_folder(
                "docs-1",
                ignore_perms=False,
                fs_watcher_enabled=False,
                rescan_interval_s=900,
                ignore_delete=True,
                min_disk_free_pct=5,
                order="newestFirst",
            )

        self.assertTrue(ok)
        body = put_payloads[0]
        self.assertFalse(body["ignorePerms"])
        self.assertFalse(body["fsWatcherEnabled"])
        self.assertEqual(body["rescanIntervalS"], 900)
        self.assertTrue(body["ignoreDelete"])
        self.assertEqual(body["minDiskFree"], {"value": 5.0, "unit": "%"})
        self.assertEqual(body["order"], "newestFirst")

    def test_get_and_update_options(self):
        client = self._make_client()
        put_payloads = []

        def fake_req(endpoint, method="GET", payload=None, timeout=5.0):
            if method == "GET" and endpoint == "/rest/config/options":
                return 200, {
                    "maxSendKbps": 0,
                    "maxRecvKbps": 0,
                    "localAnnounceEnabled": True,
                    "globalAnnounceEnabled": True,
                    "relaysEnabled": True,
                    "natEnabled": True,
                }
            if method == "PUT" and endpoint == "/rest/config/options":
                put_payloads.append(payload)
                return 200, {}
            return 404, {}

        with mock.patch.object(client, "_send_request", side_effect=fake_req):
            opts = client.get_options()
            self.assertEqual(opts["maxSendKbps"], 0)
            ok = client.update_options(max_send_kbps=500, relays_enabled=False)

        self.assertTrue(ok)
        self.assertEqual(put_payloads[0]["maxSendKbps"], 500)
        self.assertFalse(put_payloads[0]["relaysEnabled"])

    def test_local_daemon_manual_stop_flag_and_restart_reset(self):
        daemon = syncthing_manager.LocalSyncthingDaemon(exe_path="syncthing.exe")
        self.assertFalse(daemon.manual_stopped)
        with mock.patch.object(syncthing_manager.SyncthingClient, "is_online", return_value=False):
            daemon.stop(custom_port="8384", api_key="k", manual=True)
        self.assertTrue(daemon.manual_stopped)
        with mock.patch.object(daemon, "is_running", return_value=True):
            daemon.start(custom_port="8384")
        self.assertFalse(daemon.manual_stopped)
        daemon.mark_manual_stop(True)
        self.assertTrue(daemon.manual_stopped)
        daemon.mark_manual_stop(False)
        self.assertFalse(daemon.manual_stopped)


if __name__ == "__main__":
    unittest.main()
