import json
import os
import re
import unittest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
CAPABILITIES_PATH = os.path.join(REPO_ROOT, "src-tauri", "capabilities", "default.json")
LIB_RS_PATH = os.path.join(REPO_ROOT, "src-tauri", "src", "lib.rs")
CARGO_TOML_PATH = os.path.join(REPO_ROOT, "src-tauri", "Cargo.toml")


def _check_rust_delimiters(source: str) -> tuple[bool, str]:
    """Verify balanced (), [], {} in Rust source ignoring comments, strings, raw strings, and char literals."""
    pairs = {"(": ")", "[": "]", "{": "}"}
    closing = {")": "(", "]": "[", "}": "{"}
    stack: list[tuple[str, int]] = []
    i = 0
    n = len(source)
    line = 1

    while i < n:
        ch = source[i]
        if ch == "\n":
            line += 1
            i += 1
            continue

        # Line comment
        if ch == "/" and i + 1 < n and source[i + 1] == "/":
            nl = source.find("\n", i + 2)
            i = n if nl == -1 else nl
            continue

        # Block comment (supports Rust nested block comments)
        if ch == "/" and i + 1 < n and source[i + 1] == "*":
            depth = 1
            i += 2
            while i < n and depth > 0:
                if source[i] == "\n":
                    line += 1
                elif source[i] == "/" and i + 1 < n and source[i + 1] == "*":
                    depth += 1
                    i += 2
                    continue
                elif source[i] == "*" and i + 1 < n and source[i + 1] == "/":
                    depth -= 1
                    i += 2
                    continue
                i += 1
            if depth != 0:
                return False, f"Unclosed block comment near line {line}"
            continue

        # Raw string literal: r"..." or r#"..."# (and b"...", br#"..."#)
        if ch in ("r", "b") and i + 1 < n:
            j = i + 1
            if ch == "b" and j < n and source[j] == "r":
                j += 1
            if (ch == "r" or (ch == "b" and source[i + 1] == "r")) and j < n:
                hashes = 0
                while j < n and source[j] == "#":
                    hashes += 1
                    j += 1
                if j < n and source[j] == '"':
                    end_marker = '"' + ("#" * hashes)
                    j += 1
                    end_idx = source.find(end_marker, j)
                    if end_idx == -1:
                        return False, f"Unclosed raw string near line {line}"
                    line += source[j:end_idx].count("\n")
                    i = end_idx + len(end_marker)
                    continue

        # Normal string literal
        if ch == '"':
            i += 1
            while i < n:
                if source[i] == "\n":
                    line += 1
                elif source[i] == "\\":
                    i += 2
                    continue
                elif source[i] == '"':
                    i += 1
                    break
                i += 1
            else:
                return False, f"Unclosed string literal near line {line}"
            continue

        # Character literal vs lifetime ('a / '_ / 'static)
        if ch == "'":
            if i + 1 < n and source[i + 1] == "\\":
                i += 3  # skip ', \, and escaped char
                while i < n and source[i] != "'" and source[i] != "\n":
                    i += 1
                if i < n and source[i] == "'":
                    i += 1
                continue
            if i + 2 < n and source[i + 2] == "'" and source[i + 1] != "'":
                i += 3
                continue
            # Lifetime token; advance past quote only
            i += 1
            continue

        if ch in pairs:
            stack.append((ch, line))
        elif ch in closing:
            if not stack or stack[-1][0] != closing[ch]:
                expected = stack[-1][0] if stack else "<empty>"
                return False, f"Mismatched closing '{ch}' at line {line} (top={expected})"
            stack.pop()
        i += 1

    if stack:
        unclosed = ", ".join(f"'{c}'@L{ln}" for c, ln in stack[-5:])
        return False, f"Unclosed delimiters: {unclosed}"
    return True, "balanced"


def _extract_block(source: str, anchor: str) -> str:
    """Extract brace-delimited block starting at trailing '{' of anchor or first '{' after anchor."""
    idx = source.find(anchor)
    if idx == -1:
        raise AssertionError(f"Anchor not found: {anchor}")
    if anchor.endswith("{"):
        brace_start = idx + len(anchor) - 1
    else:
        brace_start = source.find("{", idx)
    if brace_start == -1:
        raise AssertionError(f"Opening brace not found after: {anchor}")

    depth = 0
    i = brace_start
    n = len(source)
    while i < n:
        ch = source[i]
        if ch == "/" and i + 1 < n and source[i + 1] == "/":
            nl = source.find("\n", i + 2)
            i = n if nl == -1 else nl
            continue
        if ch == '"':
            i += 1
            while i < n:
                if source[i] == "\\":
                    i += 2
                    continue
                if source[i] == '"':
                    i += 1
                    break
                i += 1
            continue
        if ch == "'":
            if i + 1 < n and source[i + 1] == "\\":
                i += 3
                while i < n and source[i] != "'" and source[i] != "\n":
                    i += 1
                if i < n and source[i] == "'":
                    i += 1
                continue
            if i + 2 < n and source[i + 2] == "'" and source[i + 1] != "'":
                i += 3
                continue
            i += 1
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return source[idx : i + 1]
        i += 1
    raise AssertionError(f"Unclosed block for anchor: {anchor}")


class TestRustAndCapabilitiesContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(CAPABILITIES_PATH, "r", encoding="utf-8") as fh:
            cls.cap_raw = fh.read()
        cls.cap = json.loads(cls.cap_raw)
        with open(LIB_RS_PATH, "r", encoding="utf-8") as fh:
            cls.lib_rs = fh.read()
        with open(CARGO_TOML_PATH, "r", encoding="utf-8") as fh:
            cls.cargo_toml = fh.read()

    def test_01_capabilities_allowlists_main_and_share_window(self):
        self.assertEqual(self.cap.get("identifier"), "default")
        self.assertEqual(
            self.cap.get("windows"),
            ["main", "share-window", "transfer-window"],
        )
        perms = self.cap.get("permissions", [])
        self.assertIn("core:default", perms)
        for required_perm in ("allow-call-core-api", "allow-exit-app", "allow-open-backend-window"):
            self.assertIn(required_perm, perms)

        backend_cap_path = os.path.join(REPO_ROOT, "src-tauri", "capabilities", "backend-window.json")
        with open(backend_cap_path, "r", encoding="utf-8") as fh:
            backend_cap = json.loads(fh.read())
        self.assertEqual(backend_cap.get("windows"), ["backend-window"])
        self.assertIs(backend_cap.get("local"), True)
        backend_perms = backend_cap.get("permissions", [])
        self.assertIn("core:default", backend_perms)
        # Tauri v2 RuntimeAuthority::is_denied ignores window/webview labels and denies
        # commands globally per Origin (local vs remote). Rely on default-deny omission here.
        self.assertNotIn("deny-call-core-api", backend_perms)
        self.assertNotIn("deny-exit-app", backend_perms)
        self.assertNotIn("allow-call-core-api", backend_perms)
        self.assertNotIn("allow-exit-app", backend_perms)

    def test_02_lib_rs_delimiters_and_syntax_sanity(self):
        ok, msg = _check_rust_delimiters(self.lib_rs)
        self.assertTrue(ok, f"Rust delimiter check failed: {msg}")
        for fn_anchor in (
            "fn sanitize_cli_share_path(",
            "fn parse_share_cli_action(",
            "fn open_or_focus_share_window(",
            "async fn wait_for_core_service_ready(",
            "async fn handle_share_cli_action(",
            "async fn open_share_window(",
            "fn close_share_window(",
            "fn get_share_window_target(",
            "pub fn run()",
        ):
            block = _extract_block(self.lib_rs, fn_anchor)
            ok_fn, msg_fn = _check_rust_delimiters(block)
            self.assertTrue(ok_fn, f"{fn_anchor} unbalanced: {msg_fn}")

    def test_03_share_window_unlocked_non_modal_attributes_and_no_recenter(self):
        fn_block = _extract_block(self.lib_rs, "fn open_or_focus_share_window(")
        self.assertIn('WebviewUrl::App("index.html?window=share".into())', fn_block)
        self.assertIn('.title("Share via MyServer")', fn_block)
        self.assertIn(".inner_size(400.0, 560.0)", fn_block)
        self.assertIn(".resizable(false)", fn_block)
        self.assertIn(".decorations(false)", fn_block)
        self.assertIn(".transparent(true)", fn_block)
        self.assertIn(".shadow(false)", fn_block)
        self.assertIn(".always_on_top(false)", fn_block)

        # Must never lock wizard mode or touch WizardWindowState / main window
        self.assertNotIn("set_wizard_mode", fn_block)
        self.assertNotIn("WizardWindowState", fn_block)
        self.assertNotIn('get_webview_window("main")', fn_block)

        # Existing window branch must emit myserver:share-target via serde_json::to_string and NOT call .center()
        existing_branch = _extract_block(fn_block, 'if let Some(wv) = app.get_webview_window("share-window")')
        self.assertIn("serde_json::to_string", existing_branch)
        self.assertIn("myserver:share-target", existing_branch)
        self.assertIn("wv.unminimize()", existing_branch)
        self.assertIn("wv.show()", existing_branch)
        self.assertIn("wv.set_focus()", existing_branch)
        self.assertNotIn(".center()", existing_branch)

        # New window branch centers once on initial creation
        self.assertIn(".center()", fn_block)

        # CR-01: ShareWindowState mutex must be scoped and dropped before get_webview_window / WebviewWindowBuilder
        lock_block = _extract_block(fn_block, "{\n        let state = app.state::<ShareWindowState>();")
        self.assertIn("*guard = Some(target_json.clone());", lock_block)
        lock_end = fn_block.find(lock_block) + len(lock_block)
        get_wv_pos = fn_block.find('app.get_webview_window("share-window")')
        builder_pos = fn_block.find("WebviewWindowBuilder::new(")
        self.assertLess(lock_end, get_wv_pos)
        self.assertLess(lock_end, builder_pos)
        self.assertIn("*guard = None;", fn_block)

    def test_04_close_requested_isolates_share_window_before_prevent_close(self):
        close_block = _extract_block(self.lib_rs, "tauri::WindowEvent::CloseRequested { api, .. } => {")
        guard_pos = close_block.find('window.label() == "share-window"')
        prevent_pos = close_block.find("api.prevent_close()")
        reset_pos = close_block.find("myserver:reset-home")
        hide_pos = close_block.find("window.hide()")

        self.assertNotEqual(guard_pos, -1, "Missing share-window label guard in CloseRequested")
        self.assertGreater(prevent_pos, guard_pos)
        self.assertGreater(reset_pos, guard_pos)
        self.assertGreater(hide_pos, guard_pos)

        share_guard_block = _extract_block(close_block, 'if window.label() == "share-window"')
        self.assertIn("ShareWindowState", share_guard_block)
        self.assertIn("return;", share_guard_block)
        self.assertNotIn("api.prevent_close()", share_guard_block)
        self.assertNotIn("myserver:reset-home", share_guard_block)
        self.assertNotIn("window.hide()", share_guard_block)

    def test_05_drag_drop_gated_to_main_and_not_wizard_with_serde_json(self):
        drop_block = _extract_block(self.lib_rs, "tauri::WindowEvent::DragDrop(drop_event) =>")
        label_pos = drop_block.find('window.label() != "main"')
        wizard_pos = drop_block.find("WizardWindowState")
        eval_pos = drop_block.find("wv.eval(")

        self.assertNotEqual(label_pos, -1)
        self.assertNotEqual(wizard_pos, -1)
        self.assertNotEqual(eval_pos, -1)
        self.assertLess(label_pos, eval_pos)
        self.assertLess(wizard_pos, eval_pos)

        self.assertIn("tauri::DragDropEvent::Enter", drop_block)
        self.assertIn("tauri::DragDropEvent::Drop", drop_block)
        self.assertIn("tauri::DragDropEvent::Leave", drop_block)
        self.assertIn("serde_json::to_string", drop_block)
        self.assertIn("myserver:drag-drop", drop_block)

    def test_06_single_instance_and_setup_cli_route_via_call_core_api_without_showing_main(self):
        si_idx = self.lib_rs.find("tauri_plugin_single_instance::init(")
        self.assertNotEqual(si_idx, -1)
        si_section = self.lib_rs[si_idx : si_idx + 900]
        parse_pos = si_section.find("parse_share_cli_action(&args)")
        restore_pos = si_section.find("restore_or_present_window")
        self.assertNotEqual(parse_pos, -1)
        self.assertNotEqual(restore_pos, -1)
        self.assertLess(parse_pos, restore_pos)
        self.assertIn("handle_share_cli_action(app_handle, action, true)", si_section)
        self.assertIn("return;", si_section[:restore_pos])

        # Cold-start setup suppresses should_auto_open when cli_share_action is present
        self.assertIn("should_auto_open && cli_share_action.is_none()", self.lib_rs)
        self.assertIn("handle_share_cli_action(app_handle, action, true)", self.lib_rs)

        # CLI action forwarding routes strictly through call_core_api (attaches X-MyServer-Core-Token)
        cli_block = _extract_block(self.lib_rs, "async fn handle_share_cli_action(")
        self.assertIn("wait_for_core_service_ready(15000).await", cli_block)
        self.assertIn('call_core_api(\n                "shares/resolve".to_string()', cli_block)
        self.assertIn('call_core_api(\n                "shares/quick".to_string()', cli_block)
        self.assertIn("open_or_focus_share_window", cli_block)
        self.assertNotIn("restore_or_present_window", cli_block)
        self.assertNotIn("127.0.0.1:48123", cli_block)

        # wait_for_core_service_ready polls GET /api/ping on 127.0.0.1:48123
        wait_block = _extract_block(self.lib_rs, "async fn wait_for_core_service_ready(")
        self.assertIn("GET /api/ping HTTP/1.1", wait_block)
        self.assertIn("TcpStream::connect_timeout", wait_block)

    def test_07_managed_state_and_ipc_handlers_registered(self):
        self.assertIn(".manage(ShareWindowState::default())", self.lib_rs)
        handler_match = re.search(
            r"tauri::generate_handler!\[(.*?)\]", self.lib_rs, re.DOTALL
        )
        self.assertIsNotNone(handler_match)
        handler_body = handler_match.group(1)
        for cmd in (
            "open_share_window",
            "close_share_window",
            "get_share_window_target",
        ):
            self.assertIn(cmd, handler_body)

    def test_08_rust_unit_tests_present_for_cli_parser(self):
        tests_idx = self.lib_rs.find("#[cfg(test)]\nmod tests")
        if tests_idx == -1:
            tests_idx = self.lib_rs.find("#[cfg(test)]\r\nmod tests")
        self.assertNotEqual(tests_idx, -1)
        tests_src = self.lib_rs[tests_idx:]
        self.assertIn("parse_share_cli_action", tests_src)
        self.assertIn("--share", tests_src)
        self.assertIn("--quick-share", tests_src)
        self.assertIn('Z:\\"', tests_src)

    def test_09_cargo_toml_declares_expected_proxy_and_shell_crates(self):
        deps_section = self.cargo_toml.split("[dependencies]", 1)[1].split("\n[", 1)[0]
        dep_names = sorted(
            line.split("=", 1)[0].strip()
            for line in deps_section.splitlines()
            if "=" in line and not line.strip().startswith("#")
        )
        self.assertEqual(
            dep_names,
            [
                "axum",
                "base64",
                "ed25519-dalek",
                "futures-util",
                "log",
                "mousiki",
                "myserver-stream-proto",
                "rand",
                "reqwest",
                "serde",
                "serde_json",
                "sha2",
                "str0m",
                "tauri",
                "tauri-plugin-log",
                "tauri-plugin-single-instance",
                "tokio",
                "tokio-tungstenite",
                "tower-http",
                "url",
            ],
        )
        self.assertIn('name = "myserver-screen"', self.cargo_toml)
        self.assertIn("[target.'cfg(windows)'.dependencies]", self.cargo_toml)
        self.assertIn('windows = { version = "0.62"', self.cargo_toml)

    def test_10_backend_window_proxy_and_routes_contract(self):
        routes_path = os.path.join(REPO_ROOT, "src-tauri", "src", "backend_routes.rs")
        proxy_path = os.path.join(REPO_ROOT, "src-tauri", "src", "backend_proxy.rs")
        tauri_conf_path = os.path.join(REPO_ROOT, "src-tauri", "tauri.conf.json")
        self.assertTrue(os.path.isfile(routes_path))
        self.assertTrue(os.path.isfile(proxy_path))

        with open(routes_path, "r", encoding="utf-8") as fh:
            routes_src = fh.read()
        with open(proxy_path, "r", encoding="utf-8") as fh:
            proxy_src = fh.read()
        with open(tauri_conf_path, "r", encoding="utf-8") as fh:
            tauri_conf = json.loads(fh.read())

        ok_r, msg_r = _check_rust_delimiters(routes_src)
        ok_p, msg_p = _check_rust_delimiters(proxy_src)
        self.assertTrue(ok_r, f"backend_routes.rs unbalanced: {msg_r}")
        self.assertTrue(ok_p, f"backend_proxy.rs unbalanced: {msg_p}")

        # Rust 2024 reserved keyword safety: no bare `gen` identifiers.
        self.assertIsNone(re.search(r"\blet\s+(?:mut\s+)?gen\b|\bfn\s+gen\b", routes_src + "\n" + proxy_src))

        # Global Tauri enabled for desktop-bridge.js parity with Android.
        self.assertIs(tauri_conf.get("app", {}).get("withGlobalTauri"), True)

        # Locked route timeouts & 2-strike anti-flap constants.
        self.assertIn("PROBE_LAN_TIMEOUT_MS: u64 = 1800;", routes_src)
        self.assertIn("PROBE_WAN_TIMEOUT_MS: u64 = 4000;", routes_src)
        self.assertIn("PROBE_REMOTE_TIMEOUT_MS: u64 = 2500;", routes_src)
        self.assertIn("LAN_FAIL_THRESHOLD: u32 = 2;", routes_src)
        self.assertIn("ROUTE_REFRESH_INTERVAL_SECS: u64 = 30;", routes_src)

        # Proxy streaming, CORS header stripping/allowlist/exposure, hop-by-hop handling, and Core sync hooks.
        self.assertIn("DefaultBodyLimit::disable()", proxy_src)
        self.assertIn("x-myserver-active-route", proxy_src)
        self.assertIn('lower.starts_with("access-control-")', proxy_src)
        self.assertIn('lower == "vary"', proxy_src)
        self.assertIn("AllowOrigin::list([", proxy_src)
        self.assertNotIn("AllowOrigin::mirror_request()", proxy_src)
        self.assertIn('HeaderName::from_static("content-length")', proxy_src)
        self.assertIn('HeaderName::from_static("content-disposition")', proxy_src)
        self.assertIn("connect_timeout(Duration::from_millis(4500))", proxy_src)
        self.assertIn("is_hop_by_hop_header", proxy_src)
        self.assertIn('drop_body && lower == "content-length"', proxy_src)
        self.assertIn("myserver:backend-route-changed", proxy_src)
        self.assertIn('call_core_api_json("backend/profiles"', proxy_src)
        self.assertIn('call_core_api_json("backend/route_state"', proxy_src)
        self.assertIn("/_desktop/health", proxy_src)
        self.assertIn("spawn_background_route_monitor", proxy_src)

        # Cargo.toml pins reqwest >= 0.12.6 (avoids Body::wrap_stream Sync E0277 bug).
        self.assertIn('reqwest = { version = "0.12.6"', self.cargo_toml)

        # lib.rs enforces short 5s timeout for backend/* Core calls and checks success in set_backend_route_preference.
        self.assertIn('ep.starts_with("backend/")', self.lib_rs)
        self.assertIn("5000", self.lib_rs)
        set_pref_block = _extract_block(self.lib_rs, "async fn set_backend_route_preference(")
        self.assertIn('res.get("success").and_then(|v| v.as_bool()) == Some(false)', set_pref_block)

        # Native backend-window, keep-alive hide(), WebView2 anti-suspend, bounds persistence, and IPC commands.
        self.assertIn("--disable-background-media-suspend", self.lib_rs)
        self.assertIn('WebviewUrl::App("backend/index.html".into())', self.lib_rs)
        self.assertIn(".decorations(true)", self.lib_rs)
        self.assertIn(".resizable(true)", self.lib_rs)
        self.assertIn("backend_window_bounds.json", self.lib_rs)
        self.assertIn(".manage(BackendWindowBoundsState::default())", self.lib_rs)
        self.assertIn('if window.label() == "backend-window"', self.lib_rs)
        close_guard = _extract_block(self.lib_rs, 'if window.label() == "backend-window"')
        self.assertIn("api.prevent_close()", close_guard)
        self.assertIn("window.hide()", close_guard)
        self.assertNotIn("myserver:reset-home", close_guard)

        handler_match = re.search(
            r"tauri::generate_handler!\[(.*?)\]", self.lib_rs, re.DOTALL
        )
        self.assertIsNotNone(handler_match)
        handler_body = handler_match.group(1)
        for cmd in (
            "open_backend_window",
            "hide_backend_window",
            "get_backend_bootstrap",
            "sync_backend_profiles",
            "resolve_active_backend_route",
            "set_backend_route_preference",
            "update_backend_route_config",
        ):
            self.assertIn(cmd, handler_body)

        # Batch B contracts: TLS split (H5), heartbeat (M4), profile event (H7), probe_lock (M7),
        # monitor bounds check & non-panicking proxy start (M9), route_fields_changed (M7).
        self.assertIn("pub fn is_private_or_local_url(", routes_src)
        self.assertIn("STRICT_PROBE_HTTP_CLIENT", routes_src)
        self.assertIn("LAN_PROBE_HTTP_CLIENT", routes_src)
        self.assertIn("danger_accept_invalid_certs(false)", routes_src)
        self.assertIn("pub reported_at: Option<Instant>", routes_src)

        self.assertIn("ROUTE_HEARTBEAT_INTERVAL_SECS", proxy_src)
        self.assertIn("probe_lock", proxy_src)
        self.assertIn("strict_client", proxy_src)
        self.assertIn("lan_client", proxy_src)
        self.assertIn("client_for_url", proxy_src)
        self.assertIn("myserver:backend-profiles-updated", proxy_src)

        self.assertIn("available_monitors()", self.lib_rs)
        self.assertIn("route_fields_changed", self.lib_rs)
        self.assertNotIn('.expect("Failed to start local MyServer Backend proxy")', self.lib_rs)
        self.assertIn("start_local_proxy failed:", self.lib_rs)

        # JS / sync contracts: H4 reconnectSyncWs, H7 profiles-updated listener, M5 desktop getters, M8 window.open.
        backend_pub = os.path.join(REPO_ROOT, "MyServer Desktop Companion UI", "public", "backend")
        with open(os.path.join(backend_pub, "desktop-bridge.js"), "r", encoding="utf-8") as fh:
            bridge_js = fh.read()
        with open(os.path.join(backend_pub, "desktop-modules.js"), "r", encoding="utf-8") as fh:
            modules_js = fh.read()
        with open(os.path.join(backend_pub, "index.html"), "r", encoding="utf-8") as fh:
            synced_html = fh.read()
        self.assertIn("__myserverDesktopWindowOpenWrapped", bridge_js)
        self.assertIn("reconnectSyncWs", modules_js)
        self.assertIn("disconnectRemoteControlSession", modules_js)
        self.assertIn("myserver:backend-profiles-updated", modules_js)
        self.assertIn("getActiveServerId", modules_js)
        self.assertIn("window.MyServerDesktopUI.getActiveServerId", synced_html)
        self.assertIn("window.MyServerDesktopUI.getActiveServer", synced_html)
        self.assertIn("srv.active_route === 'remote'", synced_html)
        self.assertIn("cachedPublicBaseUrl || window.__MYSERVER_ACTIVE_SERVER_URL__", synced_html)

        # Anti-refresh-loop regressions: ignore same-user JWT rotation, preserve live route snapshot,
        # avoid skeleton flash, gate 35s poll to multi-route servers, cooldown visibilitychange,
        # and let 2-strike probe confirm failover instead of rewriting route_cache on one GET error.
        self.assertIn("parseJwtSubject", modules_js)
        self.assertIn("LAST_SYNCED_FM_USER_PREFIX", modules_js)
        self.assertIn("AUTO_RECHECK_COOLDOWN_MS", modules_js)
        self.assertIn("hasAlternateRoute(active)", modules_js)
        self.assertIn("fetchDashboardSummary(false)", modules_js)
        self.assertNotIn("fetchDashboardSummary(true)", modules_js)
        self.assertNotIn("lan_fail_streak: if alt_name == \"primary\" { 0 } else { 2 }", proxy_src)
        self.assertIn("next_auth.map(|a| a.username.to_ascii_lowercase())", proxy_src)
        self.assertIn("next_auth.map(|a| !a.access_token.trim().is_empty())", proxy_src)

        # LAN default :8080 normalization & route editor UX regressions.
        self.assertIn("fn has_explicit_port_in_candidate(", routes_src)
        self.assertIn("!has_explicit_port_in_candidate(&candidate)", routes_src)
        self.assertIn("function previewBackendUrl(", modules_js)
        self.assertIn("updateModalUrlHints", modules_js)
        server_view_path = os.path.join(
            REPO_ROOT, "MyServer Desktop Companion UI", "src", "companion", "views", "ServerView.tsx"
        )
        with open(server_view_path, "r", encoding="utf-8") as fh:
            server_view_src = fh.read()
        self.assertIn("function previewBackendUrl(", server_view_src)
        self.assertIn("backendRouteEditorOpenRef", server_view_src)
        self.assertIn("syncBackendProfile(backendProfile.id, false)", server_view_src)
        # Single WAN box simplification: LAN & P2P shown read-only, manual LAN inputs removed.
        self.assertIn("msdAutoRoutesInfo", modules_js)
        self.assertNotIn("msdLanUrl", modules_js)
        self.assertNotIn("beLanInput", server_view_src)

    def test_11_tauri_acl_has_no_cross_window_deny_poisoning_and_full_invoke_parity(self):
        cap_dir = os.path.join(REPO_ROOT, "src-tauri", "capabilities")
        build_rs_path = os.path.join(REPO_ROOT, "src-tauri", "build.rs")
        caps = {}
        for fn in sorted(os.listdir(cap_dir)):
            if fn.endswith(".json"):
                with open(os.path.join(cap_dir, fn), "r", encoding="utf-8") as fh:
                    caps[fn] = json.load(fh)

        self.assertIn("default.json", caps)
        self.assertIn("backend-window.json", caps)

        def _perm_id(entry):
            return entry if isinstance(entry, str) else entry.get("identifier", "")

        local_allows = {}
        local_denies = {}
        for fn, cap_obj in caps.items():
            if cap_obj.get("local", True) is False:
                continue
            for entry in cap_obj.get("permissions", []):
                pid = _perm_id(entry)
                if pid.startswith("allow-"):
                    local_allows.setdefault(pid[len("allow-"):], []).append(fn)
                elif pid.startswith("deny-"):
                    local_denies.setdefault(pid[len("deny-"):], []).append(fn)

        # In Tauri v2, is_denied() ignores window/webview labels and blocks globally per Origin.
        poisoned = {
            cmd: {"denied_in": deny_files, "allowed_in": local_allows[cmd]}
            for cmd, deny_files in local_denies.items()
            if cmd in local_allows
        }
        self.assertEqual(
            poisoned,
            {},
            f"Global Tauri v2 ACL deny rules poison commands allowed on other local windows: {poisoned}",
        )

        # 1-to-1 parity between lib.rs generate_handler![] and build.rs APP_COMMANDS
        handler_match = re.search(r"tauri::generate_handler!\[(.*?)\]", self.lib_rs, re.DOTALL)
        self.assertIsNotNone(handler_match)
        handlers = set(re.findall(r"\b([a-z_0-9]+)\b", handler_match.group(1)))

        with open(build_rs_path, "r", encoding="utf-8") as fh:
            build_rs = fh.read()
        build_section = build_rs.split("APP_COMMANDS", 1)[1].split("];", 1)[0]
        build_cmds = set(re.findall(r'"([a-z_0-9]+)"', build_section))
        self.assertEqual(handlers, build_cmds)

        def _to_allow(cmd_name):
            return "allow-" + cmd_name.replace("_", "-")

        # Every invoke(...) in Companion UI src/ must be registered and allowed in default.json
        ui_src = os.path.join(REPO_ROOT, "MyServer Desktop Companion UI", "src")
        ui_cmds = set()
        for root, _, files in os.walk(ui_src):
            if "__tests__" in root:
                continue
            for fn in files:
                if not fn.endswith((".ts", ".tsx")):
                    continue
                with open(os.path.join(root, fn), "r", encoding="utf-8", errors="ignore") as fh:
                    txt = fh.read()
                for m in re.finditer(r"invoke\(\s*['\"]([a-z_0-9]+)['\"]", txt):
                    ui_cmds.add(m.group(1))
        default_perms = {_perm_id(p) for p in caps["default.json"].get("permissions", [])}
        self.assertEqual(sorted(c for c in ui_cmds if c not in handlers), [])
        self.assertEqual(sorted(c for c in ui_cmds if _to_allow(c) not in default_perms), [])

        # Every invoke*(...) in public/backend/ must be registered and allowed in backend-window.json
        be_dir = os.path.join(REPO_ROOT, "MyServer Desktop Companion UI", "public", "backend")
        be_cmds = set()
        for root, _, files in os.walk(be_dir):
            for fn in files:
                if not fn.endswith((".js", ".html")):
                    continue
                with open(os.path.join(root, fn), "r", encoding="utf-8", errors="ignore") as fh:
                    txt = fh.read()
                for m in re.finditer(r"invoke[A-Za-z0-9_]*\(\s*['\"]([a-z_0-9]+)['\"]", txt):
                    be_cmds.add(m.group(1))
        backend_perms = {_perm_id(p) for p in caps["backend-window.json"].get("permissions", [])}
        self.assertEqual(sorted(c for c in be_cmds if c not in handlers), [])
        self.assertEqual(sorted(c for c in be_cmds if _to_allow(c) not in backend_perms), [])

        # Every callCoreApi("...") endpoint must satisfy validate_core_api_endpoint()
        bad_eps = []
        for root, _, files in os.walk(ui_src):
            if "__tests__" in root:
                continue
            for fn in files:
                if not fn.endswith((".ts", ".tsx")):
                    continue
                with open(os.path.join(root, fn), "r", encoding="utf-8", errors="ignore") as fh:
                    txt = fh.read()
                for m in re.finditer(r'callCoreApi\(\s*"([^"]+)"', txt):
                    ep = m.group(1)
                    norm = ep.lstrip("/")
                    if (
                        not ep
                        or ".." in ep
                        or not norm
                        or "//" in norm
                        or not all((c.isalnum() and c.isascii()) or c in "_/-" for c in ep)
                    ):
                        bad_eps.append((fn, ep))
        self.assertEqual(bad_eps, [])

    def test_12_installer_postinstall_handles_runasadmin_without_code_740(self):
        iss_path = os.path.join(REPO_ROOT, "installer.iss")
        with open(iss_path, "r", encoding="utf-8") as fh:
            iss = fh.read()
        run_lines = [
            ln.strip()
            for ln in iss.splitlines()
            if ln.strip().startswith('Filename: "{app}\\{#MyAppExeName}"')
        ]
        self.assertGreaterEqual(len(run_lines), 2)
        for ln in run_lines:
            self.assertIn("shellexec", ln, f"Missing shellexec flag (risks WinError 740): {ln}")
        self.assertTrue(any("runasoriginaluser" in ln and "not IsAppRunAsAdminSet" in ln for ln in run_lines))
        self.assertTrue(any("runascurrentuser" in ln and "IsAppRunAsAdminSet" in ln for ln in run_lines))
        self.assertIn("function IsAppRunAsAdminSet(): Boolean;", iss)
        self.assertIn("AppCompatFlags\\Layers", iss)


if __name__ == "__main__":
    unittest.main()
