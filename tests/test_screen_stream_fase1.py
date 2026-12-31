import os
import re
import sys
import tempfile
import unittest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

try:
    import test_phase11_tauri_contract as tauri_contract
except ImportError:
    from tests import test_phase11_tauri_contract as tauri_contract

import build_installer_package

NEW_RS_FILES = (
    "src-tauri/src/bin/myserver_screen.rs",
    "src-tauri/src/screen_host/mod.rs",
    "src-tauri/src/screen_host/capture_dxgi.rs",
    "src-tauri/src/screen_host/encode_mft.rs",
    "src-tauri/src/screen_host/audio_wasapi.rs",
    "src-tauri/src/screen_host/input_win32.rs",
    "src-tauri/src/screen_host/webrtc_session.rs",
    "src-tauri/src/screen_supervisor.rs",
)

ALL_TOUCHED_RS_FILES = NEW_RS_FILES + (
    "src-tauri/src/lib.rs",
    "src-tauri/src/backend_proxy.rs",
    "src-tauri/build.rs",
)


def _read(rel_path: str) -> str:
    with open(os.path.join(REPO_ROOT, rel_path), "r", encoding="utf-8") as fh:
        return fh.read()


class TestScreenStreamFase1(unittest.TestCase):
    def test_01_all_rust_files_balanced_and_rust_2024_safe(self):
        for rel in ALL_TOUCHED_RS_FILES:
            src = _read(rel)
            ok, msg = tauri_contract._check_rust_delimiters(src)
            self.assertTrue(ok, f"{rel} delimiter check failed: {msg}")
            self.assertIsNone(
                re.search(r"\blet\s+(?:mut\s+)?gen\b|\bfn\s+gen\b", src),
                f"{rel} uses Rust 2024 reserved keyword `gen`",
            )
            # In Rust 2024, extern blocks must be written `unsafe extern "system"`.
            bare_extern = re.search(r"(?<!unsafe\s)extern\s+\"system\"\s*\{", src)
            self.assertIsNone(
                bare_extern,
                f"{rel} contains bare extern \"system\" block without `unsafe`",
            )

    def test_02_no_forbidden_integrations_in_screen_stream_files(self):
        forbidden = re.compile(r"\b(sunshine|moonlight|easytier)\b", re.IGNORECASE)
        for rel in NEW_RS_FILES:
            src = _read(rel)
            m = forbidden.search(src)
            self.assertIsNone(m, f"{rel} references forbidden integration: {m.group(0) if m else ''}")

    def test_03_capture_dxgi_supports_optimus_wgc_fallback_and_secure_desktop(self):
        src = _read("src-tauri/src/screen_host/capture_dxgi.rs")
        for needle in (
            "EnumAdapters1",
            "DuplicateOutput",
            "D3D_DRIVER_TYPE_UNKNOWN",
            "DXGI_ERROR_ACCESS_LOST",
            "DXGI_ERROR_DEVICE_REMOVED",
            "DXGI_ERROR_WAIT_TIMEOUT",
            "WgcFallback",
            "secure_desktop_warning",
            "GetDpiForMonitor",
            "compute_virtual_bounds",
            "map_norm_to_virtual_desktop",
            "IdleKeepaliveTracker",
            "RecoveryBackoff",
        ):
            self.assertIn(needle, src, f"Missing {needle} in capture_dxgi.rs")

    def test_04_encode_mft_supports_hw_priority_low_latency_bt709_and_idr_cooldown(self):
        src = _read("src-tauri/src/screen_host/encode_mft.rs")
        for needle in (
            "NVENC",
            "AMF",
            "QSV",
            "SoftwareMft",
            "CODECAPI_AV_LOW_LATENCY_MODE",
            "CODECAPI_AV_ENC_MPV_DEFAULT_B_PICTURE_COUNT",
            "CODECAPI_AV_ENC_VIDEO_FORCE_KEY_FRAME",
            "MFVideoFormat_NV12",
            "MFVideoFormat_H264",
            "MFVideoPrimaries_BT709",
            "bgra_to_nv12_bt709",
            "KeyframeGate",
            "DEFAULT_KEYFRAME_COOLDOWN_MS: u64 = 250",
            "BitrateController",
            "RouteTier::Lan",
            "RouteTier::P2p",
            "RouteTier::Relay",
        ):
            self.assertIn(needle, src, f"Missing {needle} in encode_mft.rs")

    def test_05_audio_wasapi_supports_opus_mute_restore_and_device_recovery(self):
        src = _read("src-tauri/src/screen_host/audio_wasapi.rs")
        for needle in (
            "AUDCLNT_STREAMFLAGS_LOOPBACK",
            "AUDCLNT_E_DEVICE_INVALIDATED",
            "IAudioEndpointVolume",
            "restore_local_mute",
            "mousiki",
            "LowDelay",
            "OPUS_SAMPLE_RATE: u32 = 48_000",
            "resample_interleaved_f32",
            "check_device_changed",
        ):
            self.assertIn(needle, src, f"Missing {needle} in audio_wasapi.rs")

    def test_06_input_win32_supports_virtualdesk_deadman_300ms_and_uipi(self):
        src = _read("src-tauri/src/screen_host/input_win32.rs")
        for needle in (
            "MOUSEEVENTF_VIRTUALDESK",
            "KEYEVENTF_SCANCODE",
            "KEYEVENTF_UNICODE",
            "PermissionMode::ViewOnly",
            "DeadManWatchdog",
            "release_all_inputs",
            "poll_dead_man",
            "is_foreground_more_elevated",
            "uipi_blocked",
            "TokenElevation",
        ):
            self.assertIn(needle, src, f"Missing {needle} in input_win32.rs")

    def test_07_webrtc_session_enforces_str0m_loop_mtu_stun_and_stats(self):
        src = _read("src-tauri/src/screen_host/webrtc_session.rs")
        for needle in (
            "MAX_RTP_PAYLOAD_MTU: usize = 1200",
            "poll_output()",
            "Output::Timeout",
            "Output::Transmit",
            "Candidate::host",
            "Candidate::server_reflexive",
            "GetAdaptersAddresses",
            "discover_stun_reflexive_addr",
            "parse_stun_xor_mapped_addr",
            "classify_route_tier",
            "SelfMirrorGuard",
            "StreamStatsSnapshot",
            "HostConfirmRequest",
            "PrivacyPause",
            "TargetKind::PcHost",
        ):
            self.assertIn(needle, src, f"Missing {needle} in webrtc_session.rs")

    def test_08_supervisor_uses_job_object_and_hooks_exit_and_account_switch(self):
        sup = _read("src-tauri/src/screen_supervisor.rs")
        for needle in (
            "JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE",
            "CreateJobObjectW",
            "SetInformationJobObject",
            "AssignProcessToJobObject",
            "on_account_context_changed",
            "shutdown_supervisor",
            "open_or_focus_screen_viewer_window",
            "screen-viewer",
            "screen_host_start",
            "screen_host_stop",
            "screen_host_generate_pin",
            "screen_host_decide_session",
            "screen_host_kick_session",
            "screen_host_list_trusted_peers",
            "screen_host_revoke_trusted_peer",
            "open_screen_viewer_window",
        ):
            self.assertIn(needle, sup, f"Missing {needle} in screen_supervisor.rs")

        lib_rs = _read("src-tauri/src/lib.rs")
        self.assertIn("screen_supervisor::shutdown_supervisor", lib_rs)
        self.assertIn('if window.label() == "screen-viewer"', lib_rs)
        self.assertIn(".manage(screen_supervisor::ScreenSupervisorState::default())", lib_rs)
        self.assertEqual(lib_rs.count('window.label() == "screen-viewer"'), 1)

        proxy_rs = _read("src-tauri/src/backend_proxy.rs")
        self.assertIn("screen_supervisor::on_account_context_changed", proxy_rs)

    def test_09_ci_staging_signing_and_windows_firewall_rules(self):
        wf = _read(".github/workflows/build-release.yml")
        self.assertGreaterEqual(wf.count("myserver-screen.exe"), 5)

        iss = _read("installer.iss")
        self.assertIn('MyServer Screen Stream UDP', iss)
        self.assertIn(r'program=""{app}\myserver-screen.exe""', iss)
        self.assertIn("protocol=UDP", iss)
        self.assertIn("/IM myserver-screen.exe", iss)
        self.assertEqual(
            iss,
            build_installer_package.render_installer_iss(
                build_installer_package.VERSION, build_installer_package.APP_NAME
            ),
        )

        with tempfile.TemporaryDirectory() as tmp:
            bin_dir = os.path.join(tmp, "src-tauri", "target", "release")
            staging = os.path.join(tmp, "staging")
            os.makedirs(bin_dir, exist_ok=True)
            os.makedirs(staging, exist_ok=True)
            src_exe = os.path.join(bin_dir, "myserver-screen.exe")
            with open(src_exe, "wb") as fh:
                fh.write(b"MZ-screen-sidecar")
            staged = build_installer_package.stage_screen_sidecar_binary(tmp, staging)
            self.assertTrue(os.path.isfile(staged))
            self.assertEqual(os.path.basename(staged), "myserver-screen.exe")

    def test_10_screen_stream_commands_registered_in_acl(self):
        import json

        lib_rs = _read("src-tauri/src/lib.rs")
        build_rs = _read("src-tauri/build.rs")
        backend_cap = json.loads(_read("src-tauri/capabilities/backend-window.json"))
        default_cap = json.loads(_read("src-tauri/capabilities/default.json"))

        handler_match = re.search(r"tauri::generate_handler!\[(.*?)\]", lib_rs, re.S)
        self.assertIsNotNone(handler_match, "Missing tauri::generate_handler! in lib.rs")
        cmds = sorted(
            set(
                c
                for c in re.findall(r"\b([a-z0-9_]+)\b", handler_match.group(1))
                if c.startswith("screen_host_") or c == "open_screen_viewer_window"
            )
        )
        self.assertIn("screen_host_set_always_on", cmds)

        backend_perms = set(backend_cap.get("permissions", []))
        default_perms = set(default_cap.get("permissions", []))
        for cmd in cmds:
            self.assertIn(f'"{cmd}"', build_rs, f"Missing {cmd} in src-tauri/build.rs APP_COMMANDS")
            perm = "allow-" + cmd.replace("_", "-")
            self.assertIn(perm, backend_perms, f"Missing {perm} in capabilities/backend-window.json")
            self.assertIn(perm, default_perms, f"Missing {perm} in capabilities/default.json")


if __name__ == "__main__":
    unittest.main()
