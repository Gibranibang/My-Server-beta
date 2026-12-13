import io
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

BETA_DIR = Path(__file__).resolve().parent.parent
if str(BETA_DIR) not in sys.path:
    sys.path.insert(0, str(BETA_DIR))

import clipboard_sync_manager as csm
import myserver_core_service as core
import remote_input_manager as rim


class _StopLoop(BaseException):
    pass


class TestAccountSwitchEcosystem(unittest.TestCase):
    def tearDown(self):
        with core._BACKEND_JWT_CACHE_LOCK:
            core._BACKEND_JWT_CACHE.clear()
        core._SSE_CONFIG_RECONNECT_NEEDED.clear()

    def test_token_cache_isolated_by_username_and_ignores_stale_backend_in_zimaos(self):
        srv = {
            "id": "srv-1",
            "ip": "192.168.1.10",
            "smb_source": "backend",
            "active_profile": "Admin",
            "credentials": {
                "Admin": {"username": "zima_admin", "password": core.config_manager.encrypt_credential("zpw")}
            },
            "backend_smb_auth": {
                "username": "alice",
                "password": core.config_manager.encrypt_credential("apw"),
                "access_token": "",
                "role": "user",
            },
        }
        cfg = {"servers": [srv], "active_server_id": "srv-1"}

        with mock.patch.object(core.config_manager, "load_or_create_config", return_value=cfg), \
             mock.patch.object(core.config_manager, "get_active_server", return_value=srv), \
             mock.patch.object(core, "_verify_backend_account", return_value=(200, {"access_token": "tok_alice", "role": "user"})) as v_mock:
            t1 = core._resolve_backend_bearer_token_for_url("http://192.168.1.10:8080/api/v1/events/stream")
            self.assertEqual(t1, "tok_alice")
            v_mock.assert_called_once_with("http://192.168.1.10:8080", "alice", "apw")

        # Switching to user bob on the same server & URL must NOT reuse cached alice token
        srv["backend_smb_auth"]["username"] = "bob"
        srv["backend_smb_auth"]["password"] = core.config_manager.encrypt_credential("bpw")
        srv["backend_smb_auth"]["access_token"] = ""
        with mock.patch.object(core.config_manager, "load_or_create_config", return_value=cfg), \
             mock.patch.object(core.config_manager, "get_active_server", return_value=srv), \
             mock.patch.object(core, "_verify_backend_account", return_value=(200, {"access_token": "tok_bob", "role": "user"})) as v_mock:
            t2 = core._resolve_backend_bearer_token_for_url("http://192.168.1.10:8080/api/v1/events/stream")
            self.assertEqual(t2, "tok_bob")
            v_mock.assert_called_once_with("http://192.168.1.10:8080", "bob", "bpw")

        # Switching to zimaos ignores leftover backend_smb_auth token and verifies ZimaOS credentials
        srv["smb_source"] = "zimaos"
        srv["backend_smb_auth"]["access_token"] = "stale_bob_tok"
        with mock.patch.object(core.config_manager, "load_or_create_config", return_value=cfg), \
             mock.patch.object(core.config_manager, "get_active_server", return_value=srv), \
             mock.patch.object(core, "_verify_backend_account", return_value=(200, {"access_token": "tok_zima", "role": "admin"})) as v_mock:
            t3 = core._resolve_backend_bearer_token_for_url("http://192.168.1.10:8080/api/v1/events/stream")
            self.assertEqual(t3, "tok_zima")
            v_mock.assert_called_once_with("http://192.168.1.10:8080", "zima_admin", "zpw")

    def test_sse_listener_reconnects_immediately_when_account_switches_on_same_server(self):
        state = {"user": "alice", "token": "tok_alice"}

        def fake_load_cfg():
            return {
                "active_server_id": "srv_1",
                "servers": [
                    {
                        "id": "srv_1",
                        "smb_source": "backend",
                        "connections": [{"id": "c1", "url": "http://10.0.0.1:80"}],
                        "backend_smb_auth": {
                            "username": state["user"],
                            "access_token": core.config_manager.encrypt_credential(state["token"]),
                            "role": "user",
                        },
                    }
                ],
            }

        def fake_active_srv(cfg):
            return cfg["servers"][0]

        def fake_resolve(url, force_refresh=False):
            return state["token"]

        class _FakeResp:
            def __init__(self, lines, on_yield=None):
                self._lines = lines
                self._on_yield = on_yield
                self.closed = False

            def close(self):
                self.closed = True

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def __iter__(self):
                for idx, item in enumerate(self._lines):
                    if self._on_yield:
                        self._on_yield(idx)
                    yield item

        seen_auth = []

        def fake_urlopen(req, timeout=45.0):
            auth = req.get_header("Authorization")
            seen_auth.append(auth)
            if auth == "Bearer tok_alice":
                def switch_acct(idx):
                    if idx == 0:
                        state["user"] = "bob"
                        state["token"] = "tok_bob"
                return _FakeResp([b": keepalive\n", b": keepalive2\n"], on_yield=switch_acct)
            raise _StopLoop()

        with mock.patch.object(core.config_manager, "load_or_create_config", side_effect=fake_load_cfg), \
             mock.patch.object(core.config_manager, "get_active_server", side_effect=fake_active_srv), \
             mock.patch.object(core, "_get_active_server_backend_url", return_value="http://10.0.0.1:8080"), \
             mock.patch.object(core, "_resolve_backend_bearer_token_for_url", side_effect=fake_resolve), \
             mock.patch.object(core.urllib.request, "urlopen", side_effect=fake_urlopen), \
             mock.patch.object(core.time, "sleep"):
            with self.assertRaises(_StopLoop):
                core._backend_sse_listener_loop()

        self.assertEqual(seen_auth, ["Bearer tok_alice", "Bearer tok_bob"])

    def test_notify_ecosystem_context_changed_notifies_all_workers_and_clears_state(self):
        fake_resp = mock.MagicMock()
        with core._SSE_ACTIVE_RESP_LOCK:
            core._SSE_ACTIVE_RESP = fake_resp
            core._SSE_CONNECTED_META = {"url": "http://10.0.0.1:8080", "token": "tok_a", "device_id": "desktop-1"}
        with core._PENDING_CROSS_OPEN_LOCK:
            core._PENDING_CROSS_OPEN_QUEUE.append({"request_id": "req-stale"})
        csm._LAST_CLIP_ID = "clip-old"

        try:
            with mock.patch.object(core, "_disconnect_backend_realtime_session") as disc_mock, \
                 mock.patch.object(csm, "notify_connection_changed", wraps=csm.notify_connection_changed) as csm_mock, \
                 mock.patch.object(rim, "notify_connection_changed", wraps=rim.notify_connection_changed) as rim_mock:
                core._notify_ecosystem_context_changed(
                    reason="smb_source_backend",
                    prev_snapshot={"backend_url": "http://10.0.0.1:8080", "token": "tok_a", "device_id": "desktop-1"},
                )

            disc_mock.assert_called_once_with("http://10.0.0.1:8080", "tok_a", "desktop-1")
            fake_resp.close.assert_called_once()
            self.assertTrue(core._SSE_CONFIG_RECONNECT_NEEDED.is_set())
            self.assertEqual(core._PENDING_CROSS_OPEN_QUEUE, [])
            self.assertIsNone(csm._LAST_CLIP_ID)
            csm_mock.assert_called_once()
            rim_mock.assert_called_once()
        finally:
            with core._SSE_ACTIVE_RESP_LOCK:
                core._SSE_ACTIVE_RESP = None
                core._SSE_CONNECTED_META = {}

    def test_presence_sync_discards_registration_key_on_403(self):
        srv = {
            "id": "srv-1",
            "smb_source": "backend",
            "backend_smb_auth": {
                "username": "bob",
                "password": core.config_manager.encrypt_credential("pw"),
                "access_token": core.config_manager.encrypt_credential("tok_bob"),
            },
        }
        cfg = {"servers": [srv]}
        reg_keys = {("srv-1", "backend", "bob")}

        with mock.patch.object(core.config_manager, "load_or_create_config", return_value=cfg), \
             mock.patch.object(core, "_get_active_server_backend_url", return_value="http://10.0.0.1:8080"), \
             mock.patch.object(core, "_backend_authenticated_request", return_value=(403, {"detail": "Forbidden"}, "")):
            core._sync_desktop_device_presence_once(reg_keys)

        self.assertNotIn(("srv-1", "backend", "bob"), reg_keys)

    def test_always_run_as_admin_compat_tokens_and_settings_payload(self):
        self.assertEqual(core._parse_compat_tokens("~ HIGHDPIAWARE RUNASADMIN "), ["HIGHDPIAWARE", "RUNASADMIN"])
        self.assertEqual(core._parse_compat_tokens(""), [])
        cfg = {"always_run_as_admin": True}
        with mock.patch.object(core.config_manager, "load_or_create_config", return_value=cfg), \
             mock.patch.object(core, "is_autorun_enabled", return_value=False), \
             mock.patch.object(core, "is_explorer_context_menu_enabled", return_value=False), \
             mock.patch.object(core, "is_running_as_admin", return_value=False), \
             mock.patch.object(core, "_get_backend_health_info", return_value={"online": False}):
            payload = core._build_load_settings_payload()
        self.assertTrue(payload["alwaysRunAsAdmin"])
        self.assertFalse(payload["isRunningAsAdmin"])


if __name__ == "__main__":
    unittest.main()
