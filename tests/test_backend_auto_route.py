import copy
import ctypes
import sys
import types
import unittest
from unittest import mock

import os

BETA_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BETA_DIR not in sys.path:
    sys.path.insert(0, BETA_DIR)


def _install_linux_win_stubs():
    if not hasattr(ctypes, "windll"):
        class _DummyDll:
            def __getattr__(self, _name):
                return types.SimpleNamespace(argtypes=None, restype=None, __call__=lambda *a, **k: 0)

        class _Windll:
            def __getattr__(self, _name):
                return _DummyDll()

        ctypes.windll = _Windll()
        ctypes.WinDLL = lambda *a, **k: _DummyDll()

    if "winreg" not in sys.modules:
        sys.modules["winreg"] = types.SimpleNamespace(
            HKEY_CURRENT_USER=0,
            HKEY_LOCAL_MACHINE=1,
            KEY_READ=0,
            REG_SZ=1,
            OpenKey=lambda *a, **k: None,
            QueryValueEx=lambda *a, **k: ("", 0),
            CloseKey=lambda *a, **k: None,
        )


_install_linux_win_stubs()
import config_manager  # noqa: E402
import myserver_core_service as core  # noqa: E402


class TestBackendAutoRouteSchema(unittest.TestCase):
    def test_normalize_backend_url_valid_cases(self):
        self.assertEqual(config_manager.normalize_backend_url(""), "")
        self.assertEqual(config_manager.normalize_backend_url("   "), "")
        self.assertEqual(
            config_manager.normalize_backend_url("192.0.2.20", default_port=8080),
            "http://192.0.2.20:8080",
        )
        self.assertEqual(
            config_manager.normalize_backend_url("http://192.0.2.20", default_port=8080),
            "http://192.0.2.20:8080",
        )
        self.assertEqual(
            config_manager.normalize_backend_url("http://192.0.2.20:80", default_port=8080),
            "http://192.0.2.20",
        )
        self.assertEqual(
            config_manager.normalize_backend_url("https://192.0.2.20", default_port=8080),
            "https://192.0.2.20",
        )
        self.assertEqual(
            config_manager.normalize_backend_url("::1", default_port=8080),
            "http://[::1]:8080",
        )
        self.assertEqual(
            config_manager.normalize_backend_url("zimaos.local", default_port=8080),
            "http://zimaos.local:8080",
        )
        self.assertEqual(
            config_manager.normalize_backend_url("nas.example.com", default_port=8080),
            "https://nas.example.com",
        )
        self.assertEqual(
            config_manager.normalize_backend_url("https://nas.example.com:443/api/v1"),
            "https://nas.example.com",
        )
        self.assertEqual(
            config_manager.normalize_backend_url("https://nas.example.com:8443/"),
            "https://nas.example.com:8443",
        )
        self.assertEqual(
            config_manager.normalize_backend_url("http://198.51.100.7:80/"),
            "http://198.51.100.7",
        )
        self.assertEqual(
            config_manager.normalize_backend_url("http://[::1]:9090/foo?x=1"),
            "http://[::1]:9090",
        )

    def test_normalize_backend_url_rejects_bad_inputs(self):
        for bad in (
            "javascript:alert(1)",
            "file:///etc/passwd",
            "ftp://nas.example.com",
            "https://user:pass@nas.example.com",
            "https://@evil.example.com",
            "https://nas.example.com/a b",
            "https://nas.example.com\r\nInject: 1",
            "https://nas.example.com\"x",
            "https://.nas.example.com",
            "https://nas..example.com",
            "https://nas.example.com:99999",
            "https://nas.example.com:0",
        ):
            with self.assertRaises(ValueError, msg=f"expected ValueError for {bad!r}"):
                config_manager.normalize_backend_url(bad, default_port=8080)

    def test_default_config_and_legacy_migration(self):
        default_cfg = config_manager.get_default_config()
        self.assertEqual(default_cfg["dashboard_click_target"], "backend")
        self.assertEqual(default_cfg["backend_login_mode"], "follow_file_manager")
        self.assertFalse(default_cfg["backend_preload_on_startup"])
        srv0 = default_cfg["servers"][0]
        self.assertEqual(srv0["backend_lan_url"], "")
        self.assertEqual(srv0["backend_wan_url"], "")
        self.assertEqual(srv0["backend_route_preference"], "auto")
        self.assertTrue(srv0["backend_auto_failover"])

        # Legacy config without backend route fields gets migrated safely,
        # while preserving an explicit user choice of dashboard_click_target="zimaos".
        legacy = {
            "active_server_id": "srv_1",
            "dashboard_click_target": "zimaos",
            "servers": [
                {
                    "id": "srv_1",
                    "name": "Home NAS",
                    "connections": [{"id": "c1", "name": "LAN", "url": "http://192.0.2.30"}],
                    "credentials": {},
                }
            ],
        }
        modified = config_manager.migrate_config_schema(legacy)
        self.assertTrue(modified)
        self.assertEqual(legacy["dashboard_click_target"], "zimaos")
        self.assertEqual(legacy["backend_login_mode"], "follow_file_manager")
        self.assertFalse(legacy["backend_preload_on_startup"])
        self.assertEqual(legacy["servers"][0]["backend_lan_url"], "")
        self.assertEqual(legacy["servers"][0]["backend_wan_url"], "")
        self.assertEqual(legacy["servers"][0]["backend_route_preference"], "auto")
        self.assertTrue(legacy["servers"][0]["backend_auto_failover"])

        # Legacy config missing dashboard_click_target defaults to "backend".
        legacy2 = {"servers": []}
        config_manager.migrate_config_schema(legacy2)
        self.assertEqual(legacy2["dashboard_click_target"], "backend")


class TestBackendAutoRouteResolver(unittest.TestCase):
    def setUp(self):
        self._orig_cache = dict(core._backend_url_cache)
        with core._backend_live_route_lock:
            self._orig_live = copy.deepcopy(core._backend_live_route_state)
            self._orig_last = dict(core._backend_last_notified_route)
            core._backend_live_route_state.clear()
            core._backend_last_notified_route["server_id"] = ""
            core._backend_last_notified_route["url"] = ""
        core._backend_url_cache.clear()

    def tearDown(self):
        core._backend_url_cache.clear()
        core._backend_url_cache.update(self._orig_cache)
        with core._backend_live_route_lock:
            core._backend_live_route_state.clear()
            core._backend_live_route_state.update(self._orig_live)
            core._backend_last_notified_route.clear()
            core._backend_last_notified_route.update(self._orig_last)

    def _sample_cfg(self, **srv_overrides):
        srv = {
            "id": "srv_home",
            "name": "Home NAS",
            "connections": [
                {"id": "c_lan", "name": "LAN", "url": "http://192.168.55.40"},
                {"id": "c_wan", "name": "WAN", "url": "https://nas.example.com"},
            ],
            "easytier_virtual_ip": "10.126.126.5",
            "backend_lan_url": "",
            "backend_wan_url": "https://nas.example.com",
            "backend_route_preference": "auto",
            "backend_auto_failover": True,
            "smb_source": "backend",
            "backend_smb_auth": {
                "username": "alice",
                "password": "super-secret-password",
                "access_token": "jwt-sample-token",
                "role": "user",
                "allowed_disks": ["disk1"],
            },
        }
        srv.update(srv_overrides)
        return {
            "active_server_id": "srv_home",
            "dashboard_click_target": "backend",
            "backend_login_mode": "follow_file_manager",
            "backend_preload_on_startup": False,
            "language": "id",
            "theme": "dark",
            "servers": [srv],
        }

    def test_format_backend_url_preserves_explicit_https_and_port(self):
        self.assertEqual(core._format_backend_url("https://nas.example.com", 8080), "https://nas.example.com")
        self.assertEqual(core._format_backend_url("https://nas.example.com:8443/app", 8080), "https://nas.example.com:8443")
        self.assertEqual(core._format_backend_url("http://192.0.2.40", 8080), "http://192.0.2.40")
        self.assertEqual(core._format_backend_url("192.0.2.40", 8080), "http://192.0.2.40:8080")
        self.assertEqual(core._format_backend_url("::1", 8080), "http://[::1]:8080")

    def test_explicit_backend_candidates_follow_lan_wan_p2p_order(self):
        cfg = self._sample_cfg()
        with mock.patch.object(core.config_manager, "get_dynamic_remote_info", return_value={"ip": "10.126.126.5"}):
            cands = core._get_backend_url_candidates(cfg, target_server_id="srv_home")
        self.assertEqual(
            cands,
            [
                "http://192.168.55.40:8080",
                "https://nas.example.com",
                "http://10.126.126.5:8080",
            ],
        )

        # mDNS-only LAN connection still derives primary LAN URL on :8080.
        cfg_mdns = self._sample_cfg(connections=[{"id": "c_m", "name": "mDNS", "url": "http://zimaos.local"}])
        with mock.patch.object(core.config_manager, "get_dynamic_remote_info", return_value=None):
            rc_mdns = core.config_manager.get_server_backend_route_config(cfg_mdns["servers"][0], cfg_mdns)
        self.assertEqual(rc_mdns["primary_base_url"], "http://zimaos.local:8080")

        # Manual secondary locks to WAN only.
        cfg_sec = self._sample_cfg(backend_route_preference="secondary")
        self.assertEqual(core._get_backend_url_candidates(cfg_sec, target_server_id="srv_home"), ["https://nas.example.com"])

    def test_route_state_machine_anti_flap_and_lan_relock(self):
        cfg = self._sample_cfg()
        srv = cfg["servers"][0]
        calls = []

        def mk_probe(results):
            def _probe(url, timeout):
                calls.append((url, timeout))
                return results.get(url, (False, None))
            return _probe

        with mock.patch.object(core.config_manager, "get_dynamic_remote_info", return_value={"ip": "10.126.126.5"}):
            # 1) LAN healthy -> locked to primary (1.8s timeout).
            r1 = core.resolve_backend_route_for_server(
                srv,
                cfg,
                probe_fn=mk_probe({"http://192.168.55.40:8080": (True, 8), "https://nas.example.com": (True, 45)}),
            )
            self.assertEqual(r1["active_route"], "primary")
            self.assertEqual(r1["active_base_url"], "http://192.168.55.40:8080")
            self.assertEqual(calls[0], ("http://192.168.55.40:8080", 1.8))

            # 2) First LAN failure -> anti-flap holds primary (streak=1).
            calls.clear()
            r2 = core.resolve_backend_route_for_server(
                srv,
                cfg,
                probe_fn=mk_probe({"https://nas.example.com": (True, 50)}),
                prev_state=r1,
            )
            self.assertEqual(r2["active_route"], "primary")
            self.assertTrue(r2["anti_flap_held"])
            self.assertEqual(r2["lan_fail_streak"], 1)

            # 3) Second consecutive LAN failure -> fails over to WAN HTTPS (4.0s timeout).
            calls.clear()
            r3 = core.resolve_backend_route_for_server(
                srv,
                cfg,
                probe_fn=mk_probe({"https://nas.example.com": (True, 55)}),
                prev_state=r2,
            )
            self.assertEqual(r3["active_route"], "secondary")
            self.assertEqual(r3["active_base_url"], "https://nas.example.com")
            self.assertEqual(calls[1], ("https://nas.example.com", 4.0))

            # 4) WAN also down -> falls back to P2P (2.5s timeout).
            calls.clear()
            r4 = core.resolve_backend_route_for_server(
                srv,
                cfg,
                probe_fn=mk_probe({"http://10.126.126.5:8080": (True, 30)}),
                prev_state=r3,
            )
            self.assertEqual(r4["active_route"], "remote")
            self.assertEqual(r4["active_base_url"], "http://10.126.126.5:8080")
            self.assertEqual(calls[2], ("http://10.126.126.5:8080", 2.5))

            # 5) Back home -> LAN recovers and immediately re-locks to primary.
            r5 = core.resolve_backend_route_for_server(
                srv,
                cfg,
                probe_fn=mk_probe({"http://192.168.55.40:8080": (True, 5)}),
                prev_state=r4,
            )
            self.assertEqual(r5["active_route"], "primary")
            self.assertEqual(r5["lan_fail_streak"], 0)

    def test_route_state_callback_notifies_workers_only_on_change(self):
        cfg = self._sample_cfg()
        with (
            mock.patch.object(core.config_manager, "load_or_create_config", return_value=cfg),
            mock.patch.object(core, "_notify_backend_realtime_workers") as m_notify,
            mock.patch.object(core, "_clear_backend_http_pool") as m_pool,
        ):
            code1, res1 = core._apply_reported_backend_route("srv_home", "primary", "http://192.168.55.40:8080", latency_ms=7)
            self.assertEqual(code1, 200)
            self.assertTrue(res1["notified"])
            self.assertEqual(m_notify.call_count, 1)
            self.assertEqual(m_pool.call_count, 1)

            # Same URL repeated -> no spurious reconnect storms.
            code2, res2 = core._apply_reported_backend_route("srv_home", "primary", "http://192.168.55.40:8080", latency_ms=6)
            self.assertEqual(code2, 200)
            self.assertFalse(res2["notified"])
            self.assertEqual(m_notify.call_count, 1)

            # Switching to WAN HTTPS -> updates live URL and notifies real-time workers.
            code3, res3 = core._apply_reported_backend_route("srv_home", "secondary", "https://nas.example.com", latency_ms=42)
            self.assertEqual(code3, 200)
            self.assertTrue(res3["notified"])
            self.assertEqual(m_notify.call_count, 2)
            self.assertEqual(core._get_active_server_backend_url(cfg, target_server_id="srv_home"), "https://nas.example.com")

            # Reject bad scheme.
            code_bad, _ = core._apply_reported_backend_route("srv_home", "secondary", "javascript:alert(1)")
            self.assertEqual(code_bad, 400)

    def test_profiles_snapshot_never_leaks_password_and_respects_login_mode(self):
        cfg_follow = self._sample_cfg()
        with (
            mock.patch.object(core.config_manager, "get_dynamic_remote_info", return_value={"ip": "10.126.126.5"}),
            mock.patch.object(core, "_get_desktop_device_identity", return_value={"device_id": "desktop-abc", "device_name": "DEV-PC"}),
        ):
            snap = core._build_backend_profiles_snapshot(cfg_follow)
        self.assertEqual(snap["login_mode"], "follow_file_manager")
        self.assertEqual(snap["device_id"], "desktop-abc")
        self.assertEqual(snap["device_name"], "DEV-PC")
        srv0 = snap["servers"][0]
        self.assertEqual(srv0["primary_base_url"], "http://192.168.55.40:8080")
        self.assertEqual(srv0["secondary_base_url"], "https://nas.example.com")
        self.assertEqual(srv0["remote_base_url"], "http://10.126.126.5:8080")
        self.assertEqual(srv0["auth"]["username"], "alice")
        self.assertEqual(srv0["auth"]["access_token"], "jwt-sample-token")
        self.assertNotIn("password", srv0["auth"])
        self.assertNotIn("super-secret-password", str(snap))

        # Independent mode must omit File Manager backend auth token.
        cfg_indep = self._sample_cfg()
        cfg_indep["backend_login_mode"] = "independent"
        with (
            mock.patch.object(core.config_manager, "get_dynamic_remote_info", return_value=None),
            mock.patch.object(core, "_get_desktop_device_identity", return_value={"device_id": "desktop-abc", "device_name": "DEV-PC"}),
        ):
            snap_indep = core._build_backend_profiles_snapshot(cfg_indep)
        self.assertEqual(snap_indep["login_mode"], "independent")
        self.assertIsNone(snap_indep["servers"][0]["auth"])

    def test_update_backend_route_config_persists_and_notifies(self):
        cfg = self._sample_cfg()
        with (
            mock.patch.object(core.config_manager, "load_or_create_config", return_value=cfg),
            mock.patch.object(core.config_manager, "save_config") as m_save,
            mock.patch.object(core, "_notify_backend_realtime_workers") as m_notify,
            mock.patch.object(core, "_clear_backend_http_pool") as m_pool,
            mock.patch.object(core, "_get_desktop_device_identity", return_value={"device_id": "d1", "device_name": "PC"}),
        ):
            code, res = core._update_backend_route_config({
                "server_id": "srv_home",
                "backend_lan_url": "192.0.2.88",
                "backend_wan_url": "https://remote.example.com:8443/",
                "backend_route_preference": "secondary",
                "backend_auto_failover": False,
                "backend_login_mode": "independent",
                "backend_preload_on_startup": True,
            })
        self.assertEqual(code, 200)
        self.assertTrue(res["success"])
        self.assertEqual(m_save.call_count, 1)
        self.assertEqual(m_notify.call_count, 1)
        self.assertEqual(m_pool.call_count, 1)
        self.assertEqual(cfg["servers"][0]["backend_lan_url"], "http://192.0.2.88:8080")
        self.assertEqual(cfg["servers"][0]["backend_wan_url"], "https://remote.example.com:8443")
        self.assertEqual(cfg["servers"][0]["backend_route_preference"], "secondary")
        self.assertFalse(cfg["servers"][0]["backend_auto_failover"])
        self.assertEqual(cfg["backend_login_mode"], "independent")
        self.assertTrue(cfg["backend_preload_on_startup"])

    def test_load_settings_payload_defaults_to_backend_and_exposes_new_flags(self):
        minimal_cfg = {"servers": []}
        with (
            mock.patch.object(core.config_manager, "load_or_create_config", return_value=minimal_cfg),
            mock.patch.object(core, "_get_backend_health_info", return_value={"online": False}),
        ):
            payload = core._build_load_settings_payload()
        self.assertEqual(payload["dashboardClickTarget"], "backend")
        self.assertEqual(payload["backendLoginMode"], "follow_file_manager")
        self.assertFalse(payload["backendPreloadOnStartup"])

    def test_is_jwt_expiring_soon_handles_valid_expiring_and_opaque_tokens(self):
        import base64
        import json
        import time

        def _make_jwt(exp_val):
            hdr = base64.urlsafe_b64encode(b'{"alg":"HS256","typ":"JWT"}').rstrip(b"=").decode("ascii")
            body = base64.urlsafe_b64encode(json.dumps({"sub": "u", "exp": exp_val}).encode("utf-8")).rstrip(b"=").decode("ascii")
            return f"{hdr}.{body}.sig"

        self.assertFalse(core._is_jwt_expiring_soon(""))
        self.assertFalse(core._is_jwt_expiring_soon("opaque-non-jwt-token"))
        self.assertTrue(core._is_jwt_expiring_soon(_make_jwt(time.time() + 30)))
        self.assertFalse(core._is_jwt_expiring_soon(_make_jwt(time.time() + 3600)))

    def test_resolve_bearer_matches_explicit_backend_wan_url_host(self):
        cfg = self._sample_cfg()
        cfg["active_server_id"] = "srv_other"
        cfg["servers"].append({
            "id": "srv_other",
            "name": "Other NAS",
            "connections": [{"id": "c2", "name": "LAN", "url": "http://192.168.66.10"}],
            "credentials": {},
        })
        cfg["servers"][0]["backend_wan_url"] = "https://wan-match.example.com:8443"

        def _fake_smb(srv):
            if srv["id"] == "srv_home":
                return {
                    "source": "backend",
                    "username": "homeuser",
                    "role": "user",
                    "access_token": "home-opaque-tok",
                    "hasCredentials": True,
                }
            return {
                "source": "backend",
                "username": "otheruser",
                "role": "user",
                "access_token": "other-opaque-tok",
                "hasCredentials": True,
            }

        with (
            mock.patch.object(core.config_manager, "load_or_create_config", return_value=cfg),
            mock.patch.object(core.config_manager, "get_server_smb_source_config", side_effect=_fake_smb),
        ):
            tok = core._resolve_backend_bearer_token_for_url("https://wan-match.example.com:8443/api/v1/storage/disks")
        self.assertEqual(tok, "home-opaque-tok")

    def test_profiles_snapshot_refreshes_expiring_jwt_for_active_server_only(self):
        import base64
        import json
        import time

        hdr = base64.urlsafe_b64encode(b'{"alg":"HS256","typ":"JWT"}').rstrip(b"=").decode("ascii")
        body = base64.urlsafe_b64encode(json.dumps({"sub": "u", "exp": time.time() - 10}).encode("utf-8")).rstrip(b"=").decode("ascii")
        expired_jwt = f"{hdr}.{body}.sig"

        cfg = self._sample_cfg()
        cfg["servers"].append({
            "id": "srv_inactive",
            "name": "Inactive NAS",
            "connections": [{"id": "c2", "name": "LAN", "url": "http://192.168.77.20"}],
            "credentials": {},
        })

        def _fake_smb(_srv):
            return {
                "source": "backend",
                "username": "alice",
                "role": "user",
                "access_token": expired_jwt,
                "hasCredentials": True,
            }

        with (
            mock.patch.object(core.config_manager, "get_server_smb_source_config", side_effect=_fake_smb),
            mock.patch.object(core, "_get_desktop_device_identity", return_value={"device_id": "d1", "device_name": "PC"}),
            mock.patch.object(core, "_resolve_backend_bearer_token_for_url", return_value="fresh-jwt") as m_refresh,
        ):
            snap = core._build_backend_profiles_snapshot(cfg)

        self.assertEqual(m_refresh.call_count, 1)
        by_id = {s["id"]: s for s in snap["servers"]}
        self.assertEqual(by_id["srv_home"]["auth"]["access_token"], "fresh-jwt")
        self.assertEqual(by_id["srv_inactive"]["auth"]["access_token"], expired_jwt)


if __name__ == "__main__":
    unittest.main()
