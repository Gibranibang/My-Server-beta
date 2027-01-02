mod backend_proxy;
mod backend_routes;
mod explorer_hook;
pub mod screen_host;
mod screen_supervisor;
mod wizard_state;

use tauri::{
    menu::{Menu, MenuItem},
    tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent},
    AppHandle, LogicalPosition, LogicalSize, Manager, WebviewUrl, WebviewWindow,
    WebviewWindowBuilder,
};
use std::sync::{
    atomic::{AtomicBool, Ordering},
    OnceLock,
};

static ALLOW_EXIT: AtomicBool = AtomicBool::new(false);
static CORE_AUTH_TOKEN: OnceLock<String> = OnceLock::new();
static CORE_SPAWNED_BY_TAURI: AtomicBool = AtomicBool::new(false);

fn bytes_to_hex(bytes: &[u8]) -> String {
    const HEX: &[u8; 16] = b"0123456789abcdef";
    let mut out = String::with_capacity(bytes.len() * 2);
    for &b in bytes {
        out.push(HEX[(b >> 4) as usize] as char);
        out.push(HEX[(b & 0x0f) as usize] as char);
    }
    out
}

fn fallback_entropy_bytes(buf: &mut [u8]) {
    let nanos = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    let pid = std::process::id() as u128;
    let addr = (&CORE_AUTH_TOKEN as *const OnceLock<String>) as usize as u128;
    let mut state = nanos ^ pid.rotate_left(37) ^ addr.rotate_left(73) ^ 0x9e3779b97f4a7c15_u128;
    for chunk in buf.chunks_mut(8) {
        state ^= state << 13;
        state ^= state >> 7;
        state ^= state << 17;
        state = state.wrapping_mul(0x5851f42d4c957f2d_u128).wrapping_add(1);
        let bytes = (state as u64).to_le_bytes();
        chunk.copy_from_slice(&bytes[..chunk.len()]);
    }
}

#[cfg(target_os = "windows")]
fn generate_csprng_hex_token() -> String {
    #[allow(non_snake_case)]
    #[link(name = "bcrypt")]
    unsafe extern "system" {
        fn BCryptGenRandom(
            hAlgorithm: *mut core::ffi::c_void,
            pbBuffer: *mut u8,
            cbBuffer: u32,
            dwFlags: u32,
        ) -> i32;
    }
    const BCRYPT_USE_SYSTEM_PREFERRED_RNG: u32 = 0x00000002;
    let mut buf = [0u8; 32];
    let status = unsafe {
        BCryptGenRandom(
            core::ptr::null_mut(),
            buf.as_mut_ptr(),
            buf.len() as u32,
            BCRYPT_USE_SYSTEM_PREFERRED_RNG,
        )
    };
    if status < 0 {
        trace_log(&format!("BCryptGenRandom fallback status={}", status));
        fallback_entropy_bytes(&mut buf);
    }
    bytes_to_hex(&buf)
}

#[cfg(not(target_os = "windows"))]
fn generate_csprng_hex_token() -> String {
    use std::io::Read;
    let mut buf = [0u8; 32];
    if let Ok(mut f) = std::fs::File::open("/dev/urandom") {
        if f.read_exact(&mut buf).is_ok() {
            return bytes_to_hex(&buf);
        }
    }
    trace_log("/dev/urandom read failed; using fallback entropy");
    fallback_entropy_bytes(&mut buf);
    bytes_to_hex(&buf)
}

fn get_or_init_core_token() -> &'static str {
    CORE_AUTH_TOKEN.get_or_init(generate_csprng_hex_token).as_str()
}

fn core_token_file_path() -> Option<std::path::PathBuf> {
    #[cfg(target_os = "windows")]
    {
        std::env::var("LOCALAPPDATA")
            .ok()
            .map(|p| std::path::PathBuf::from(p).join("MyServer").join("core.token"))
    }
    #[cfg(not(target_os = "windows"))]
    {
        if let Ok(local_appdata) = std::env::var("LOCALAPPDATA") {
            return Some(
                std::path::PathBuf::from(local_appdata)
                    .join("MyServer")
                    .join("core.token"),
            );
        }
        std::env::var("HOME").ok().map(|h| {
            std::path::PathBuf::from(h)
                .join(".local")
                .join("share")
                .join("MyServer")
                .join("core.token")
        })
    }
}

fn read_orphan_core_token_file() -> Option<String> {
    let path = core_token_file_path()?;
    let contents = std::fs::read_to_string(path).ok()?;
    let trimmed = contents.trim();
    if trimmed.is_empty() {
        None
    } else {
        Some(trimmed.to_string())
    }
}

fn resolve_core_api_token() -> String {
    if CORE_SPAWNED_BY_TAURI.load(Ordering::SeqCst) {
        return get_or_init_core_token().to_string();
    }
    if let Some(tok) = read_orphan_core_token_file() {
        return tok;
    }
    get_or_init_core_token().to_string()
}

const TRACE_LOG_MAX_BYTES: u64 = 2 * 1024 * 1024;
static TRACE_LOG_LOCK: std::sync::Mutex<()> = std::sync::Mutex::new(());

fn trace_log_path() -> Option<std::path::PathBuf> {
    if let Ok(local_appdata) = std::env::var("LOCALAPPDATA") {
        let trimmed = local_appdata.trim();
        if !trimmed.is_empty() {
            return Some(
                std::path::PathBuf::from(trimmed)
                    .join("MyServer")
                    .join("logs")
                    .join("trace_lib.log"),
            );
        }
    }
    #[cfg(not(target_os = "windows"))]
    {
        if let Ok(home) = std::env::var("HOME") {
            let trimmed = home.trim();
            if !trimmed.is_empty() {
                return Some(
                    std::path::PathBuf::from(trimmed)
                        .join(".local")
                        .join("share")
                        .join("MyServer")
                        .join("logs")
                        .join("trace_lib.log"),
                );
            }
        }
    }
    std::env::current_exe()
        .ok()
        .and_then(|exe| exe.parent().map(|dir| dir.join("trace_lib.log")))
}

fn trace_log(msg: &str) {
    let Some(log_file) = trace_log_path() else {
        return;
    };
    let _guard = TRACE_LOG_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    if let Some(parent) = log_file.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    if std::fs::metadata(&log_file).map(|m| m.len()).unwrap_or(0) >= TRACE_LOG_MAX_BYTES {
        let rotated = log_file.with_extension("log.1");
        let _ = std::fs::remove_file(&rotated);
        let _ = std::fs::rename(&log_file, &rotated);
    }
    let line = format!("[{}] PID {}: {}\n", chrono_now(), std::process::id(), msg);
    let _ = std::fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(&log_file)
        .and_then(|mut f| {
            use std::io::Write;
            f.write_all(line.as_bytes())
        });
}

fn chrono_now() -> String {
    format!("{:?}", std::time::SystemTime::now())
}

fn cleanup_stale_webview_locks() {
    if let Ok(local_appdata) = std::env::var("LOCALAPPDATA") {
        let webview_dir = std::path::PathBuf::from(local_appdata)
            .join("com.algithaproject.myserver.companion.beta")
            .join("EBWebView");
        if webview_dir.exists() {
            let _ = remove_lock_files_recursive(&webview_dir);
        }
    }
}

fn remove_lock_files_recursive(dir: &std::path::Path) -> std::io::Result<()> {
    if let Ok(entries) = std::fs::read_dir(dir) {
        for entry in entries.flatten() {
            let path = entry.path();
            if path.is_dir() {
                let _ = remove_lock_files_recursive(&path);
            } else if path.file_name().map_or(false, |name| {
                let s = name.to_string_lossy().to_lowercase();
                s == "lock" || s == "lockfile" || s.ends_with(".lock")
            }) {
                let _ = std::fs::remove_file(&path);
            }
        }
    }
    Ok(())
}

fn non_empty_str(val: Option<&serde_json::Value>) -> bool {
    val.and_then(|v| v.as_str())
        .map(|s| !s.trim().is_empty())
        .unwrap_or(false)
}

fn resolve_config_path() -> Option<std::path::PathBuf> {
    if let Ok(custom_dir) = std::env::var("MYSERVER_DATA_DIR") {
        let trimmed = custom_dir.trim();
        if !trimmed.is_empty() {
            let p = std::path::PathBuf::from(trimmed).join("config.json");
            if p.exists() {
                return Some(p);
            }
        }
    }
    #[cfg(target_os = "windows")]
    {
        if let Ok(local_appdata) = std::env::var("LOCALAPPDATA") {
            let p = std::path::PathBuf::from(local_appdata)
                .join("MyServer")
                .join("config.json");
            if p.exists() {
                return Some(p);
            }
        }
    }
    if let Ok(exe) = std::env::current_exe() {
        if let Some(exe_dir) = exe.parent() {
            let exe_cfg = exe_dir.join("config.json");
            if exe_cfg.exists() {
                return Some(exe_cfg);
            }
            if let Some(dir_name) = exe_dir.file_name().and_then(|n| n.to_str()) {
                let lower = dir_name.to_ascii_lowercase();
                if lower == "bin" || lower == "sandbox" {
                    if let Some(parent_cfg) = exe_dir.parent().map(|p| p.join("config.json")) {
                        if parent_cfg.exists() {
                            return Some(parent_cfg);
                        }
                    }
                }
            }
        }
    }
    if let Ok(cwd) = std::env::current_dir() {
        let cwd_cfg = cwd.join("config.json");
        if cwd_cfg.exists() {
            return Some(cwd_cfg);
        }
    }
    None
}

fn load_config_json() -> Option<serde_json::Value> {
    let config_path = resolve_config_path()?;
    let content = std::fs::read_to_string(&config_path).ok()?;
    serde_json::from_str::<serde_json::Value>(&content).ok()
}

fn extract_wizard_startup_flags(cfg: &serde_json::Value) -> (Option<bool>, bool) {
    let explicit_flag = cfg.get("first_run_setup").and_then(|v| v.as_bool());
    let easytier_remote_id = non_empty_str(cfg.get("easytier").and_then(|e| e.get("remote_id")));

    let mut has_valid_server_and_creds = false;
    if let Some(servers) = cfg.get("servers").and_then(|s| s.as_array()) {
        for srv in servers {
            let srv_id = srv
                .get("id")
                .and_then(|v| v.as_str())
                .map(str::trim)
                .unwrap_or("");
            if srv_id.is_empty() {
                continue;
            }

            let creds_ok = srv
                .get("credentials")
                .and_then(|c| c.as_object())
                .map(|creds| {
                    let flat_ok =
                        non_empty_str(creds.get("username")) && non_empty_str(creds.get("password"));
                    let profile_ok = creds.values().any(|entry| {
                        non_empty_str(entry.get("username")) && non_empty_str(entry.get("password"))
                    });
                    flat_ok || profile_ok
                })
                .unwrap_or(false);

            let has_conn_url = srv
                .get("connections")
                .and_then(|c| c.as_array())
                .map(|conns| conns.iter().any(|c| non_empty_str(c.get("url"))))
                .unwrap_or(false);

            let has_target = srv_id != "srv_default"
                || has_conn_url
                || easytier_remote_id
                || [
                    "url",
                    "zerotier_network_id",
                    "remote_id",
                    "zerotierNetworkId",
                    "remoteId",
                ]
                .iter()
                .any(|key| non_empty_str(srv.get(*key)));

            if creds_ok && has_target {
                has_valid_server_and_creds = true;
                break;
            }
        }
    }

    (explicit_flag, has_valid_server_and_creds)
}

fn set_window_taskbar_icon(window: &WebviewWindow) {
    // Set explicit window icon (updates Windows Taskbar icon immediately via WM_SETICON)
    static TASKBAR_RGBA_128: &[u8] = include_bytes!("../icons/128x128.rgba");
    let taskbar_icon = tauri::image::Image::new(TASKBAR_RGBA_128, 128, 128);
    let _ = window.set_icon(taskbar_icon);
}

fn focus_existing_wizard_window(window: &WebviewWindow) {
    let _ = window.set_always_on_top(false);
    let _ = window.center();
    set_window_taskbar_icon(window);
    let _ = window.unminimize();
    let _ = window.show();
    let _ = window.set_focus();
}

fn show_centered_wizard(window: &WebviewWindow, width: Option<f64>, height: Option<f64>) {
    let (w, h) = wizard_state::clamp_wizard_dimensions(width, height);
    let _ = window.set_always_on_top(false);
    let _ = window.set_size(tauri::Size::Logical(LogicalSize::new(w, h)));
    let _ = window.center();
    set_window_taskbar_icon(window);
    let _ = window.unminimize();
    let _ = window.show();
    let _ = window.set_focus();
}

fn apply_position_above_taskbar_internal(window: &WebviewWindow, show_window: bool) {
    trace_log("position_above_taskbar entered");
    let win_w = 370.0;
    let win_h = 412.0;
    let margin_x = 16.0;
    let margin_y = 60.0; // above taskbar

    let monitor = window
        .current_monitor()
        .ok()
        .flatten()
        .or_else(|| window.primary_monitor().ok().flatten());

    trace_log(&format!("position_above_taskbar monitor: {:?}", monitor.is_some()));

    if let Some(mon) = monitor {
        let scale = mon.scale_factor();
        let screen_pos = mon.position().to_logical::<f64>(scale);
        let screen_size = mon.size().to_logical::<f64>(scale);
        let target_x = screen_pos.x + screen_size.width - win_w - margin_x;
        let target_y = screen_pos.y + screen_size.height - win_h - margin_y;

        trace_log(&format!("set_position ({}, {})", target_x, target_y));
        let _ = window.set_position(tauri::Position::Logical(LogicalPosition::new(target_x, target_y)));
    }

    let _ = window.set_size(tauri::Size::Logical(LogicalSize::new(win_w, win_h)));
    set_window_taskbar_icon(window);

    if show_window {
        trace_log("calling window.show, unminimize, set_focus");
        let _ = window.show();
        let _ = window.unminimize();
        let _ = window.set_focus();
    }
}

fn apply_position_above_taskbar(window: &WebviewWindow) {
    apply_position_above_taskbar_internal(window, true);
}

#[tauri::command]
fn log_frontend(msg: String) {
    trace_log(&format!("FRONTEND: {}", msg));
}

#[tauri::command]
fn minimize_window(window: WebviewWindow) {
    trace_log("cmd: minimize_window");
    let _ = window.minimize();
}

#[tauri::command]
fn hide_window(window: WebviewWindow, state: tauri::State<'_, wizard_state::WizardWindowState>) {
    trace_log("cmd: hide_window");
    if !wizard_state::should_suppress_home_reset(state.is_active()) {
        let _ = window.eval("window.dispatchEvent(new CustomEvent('myserver:reset-home'));");
    }
    let _ = window.hide();
}

#[tauri::command]
fn show_window(window: WebviewWindow, state: tauri::State<'_, wizard_state::WizardWindowState>) {
    trace_log("cmd: show_window");
    if state.is_active() {
        focus_existing_wizard_window(&window);
    } else {
        let _ = window.eval("window.dispatchEvent(new CustomEvent('myserver:reset-home'));");
        let _ = window.show();
        let _ = window.set_focus();
    }
}

#[tauri::command]
fn exit_app(window: WebviewWindow, app_handle: AppHandle) {
    if matches!(window.label(), "backend-window") {
        trace_log("cmd: exit_app blocked for backend-window");
        return;
    }
    trace_log("cmd: exit_app");
    explorer_hook::stop_explorer_hook();
    screen_supervisor::shutdown_supervisor(&app_handle);
    ALLOW_EXIT.store(true, Ordering::SeqCst);
    app_handle.exit(0);
}

#[tauri::command]
fn start_drag(window: WebviewWindow) {
    let _ = window.start_dragging();
}

#[tauri::command]
fn position_above_taskbar(
    window: WebviewWindow,
    state: tauri::State<'_, wizard_state::WizardWindowState>,
) {
    if state.is_active() {
        trace_log("position_above_taskbar suppressed (wizard active)");
        return;
    }
    apply_position_above_taskbar(&window);
}

#[tauri::command]
fn set_wizard_mode(
    window: WebviewWindow,
    state: tauri::State<'_, wizard_state::WizardWindowState>,
    active: bool,
    width: Option<f64>,
    height: Option<f64>,
) -> Result<(), String> {
    trace_log(&format!("cmd: set_wizard_mode active={}", active));
    if active {
        state.set_active(true);
        show_centered_wizard(&window, width, height);
    } else {
        let was_visible = window.is_visible().unwrap_or(false);
        state.set_active(false);
        let _ = window.set_always_on_top(true);
        let _ = window.set_size(tauri::Size::Logical(LogicalSize::new(370.0, 412.0)));
        apply_position_above_taskbar_internal(&window, was_visible);
    }
    Ok(())
}

#[tauri::command]
async fn open_app_window(url: String, title: String) -> Result<(), String> {
    let clean_url = url.trim().to_string();
    if clean_url.is_empty() {
        return Err("URL tidak boleh kosong".to_string());
    }
    let win_title = if title.trim().is_empty() {
        "MyServer App".to_string()
    } else {
        title.trim().to_string()
    };

    let res = call_core_api(
        "open_app_window".to_string(),
        serde_json::json!({
            "url": clean_url,
            "title": win_title
        }),
    )
    .await?;

    if res.get("success").and_then(|v| v.as_bool()) == Some(false)
        || res.get("status").and_then(|v| v.as_str()) == Some("error")
    {
        return Err(res
            .get("message")
            .or_else(|| res.get("error"))
            .and_then(|v| v.as_str())
            .unwrap_or("Gagal membuka jendela aplikasi")
            .to_string());
    }
    Ok(())
}

pub fn validate_external_browser_url(raw: &str) -> Result<String, String> {
    let trimmed = raw.trim();
    if trimmed.is_empty() {
        return Err("URL tidak boleh kosong".to_string());
    }
    if trimmed
        .chars()
        .any(|c| c.is_control() || c.is_whitespace() || matches!(c, '"' | '\'' | '`' | '<' | '>' | '\\'))
    {
        return Err("URL mengandung karakter tidak diizinkan".to_string());
    }
    let lower = trimmed.to_ascii_lowercase();
    let rest = if lower.starts_with("https://") {
        &trimmed[8..]
    } else if lower.starts_with("http://") {
        &trimmed[7..]
    } else {
        return Err("Hanya URL http:// atau https:// yang diizinkan".to_string());
    };
    let authority = rest.split(['/', '?', '#']).next().unwrap_or("");
    if authority.is_empty() || authority.starts_with('@') {
        return Err("Host URL tidak valid".to_string());
    }
    let host_port = if let Some((_, after_at)) = authority.rsplit_once('@') {
        if after_at.is_empty() {
            return Err("Host URL tidak valid".to_string());
        }
        after_at
    } else {
        authority
    };
    let host = if host_port.starts_with('[') {
        match host_port.find(']') {
            Some(end) if end > 1 => {
                let after_bracket = &host_port[end + 1..];
                if !after_bracket.is_empty() && !after_bracket.starts_with(':') {
                    return Err("Host URL tidak valid".to_string());
                }
                &host_port[1..end]
            }
            _ => return Err("Host URL tidak valid".to_string()),
        }
    } else {
        host_port.split(':').next().unwrap_or("")
    };
    if host.is_empty() || host.starts_with('.') || host.ends_with('.') || host.contains("..") {
        return Err("Host URL tidak valid".to_string());
    }
    Ok(trimmed.to_string())
}

#[cfg(target_os = "windows")]
fn launch_url_windows(validated_url: &str) -> Result<(), String> {
    use std::ffi::OsStr;
    use std::os::windows::ffi::OsStrExt;
    #[allow(non_snake_case)]
    #[link(name = "shell32")]
    unsafe extern "system" {
        fn ShellExecuteW(
            hwnd: *mut core::ffi::c_void,
            lpOperation: *const u16,
            lpFile: *const u16,
            lpParameters: *const u16,
            lpDirectory: *const u16,
            nShowCmd: i32,
        ) -> isize;
    }
    let op: Vec<u16> = OsStr::new("open").encode_wide().chain(Some(0)).collect();
    let file: Vec<u16> = OsStr::new(validated_url).encode_wide().chain(Some(0)).collect();
    let rc = unsafe {
        ShellExecuteW(
            core::ptr::null_mut(),
            op.as_ptr(),
            file.as_ptr(),
            core::ptr::null(),
            core::ptr::null(),
            1, // SW_SHOWNORMAL
        )
    };
    if rc <= 32 {
        return Err(format!("ShellExecuteW gagal membuka URL (kode {})", rc));
    }
    Ok(())
}

#[cfg(not(target_os = "windows"))]
fn launch_url_non_windows(validated_url: &str) -> Result<(), String> {
    #[cfg(target_os = "macos")]
    let launcher = "open";
    #[cfg(not(target_os = "macos"))]
    let launcher = "xdg-open";

    std::process::Command::new(launcher)
        .arg(validated_url)
        .spawn()
        .map_err(|e| format!("Gagal membuka URL dengan {}: {}", launcher, e))?;
    Ok(())
}

#[tauri::command]
async fn open_in_browser(url: String) -> Result<(), String> {
    let validated = validate_external_browser_url(&url)?;
    #[cfg(target_os = "windows")]
    {
        launch_url_windows(&validated)?;
    }
    #[cfg(not(target_os = "windows"))]
    {
        launch_url_non_windows(&validated)?;
    }
    Ok(())
}

fn validate_core_api_endpoint(raw: &str) -> Result<String, String> {
    if raw.is_empty()
        || raw.contains("..")
        || raw.contains('\r')
        || raw.contains('\n')
        || raw.contains(' ')
        || !raw
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'/' | b'-'))
    {
        return Err("Endpoint Core API tidak valid".to_string());
    }
    let normalized = raw.trim_start_matches('/');
    if normalized.is_empty() || normalized.contains("//") {
        return Err("Endpoint Core API tidak valid".to_string());
    }
    Ok(normalized.to_string())
}

fn format_core_http_error(status_code: u16, json_str: &str) -> String {
    let trimmed = json_str.trim();
    if let Ok(json_val) = serde_json::from_str::<serde_json::Value>(trimmed) {
        if let Some(msg) = json_val
            .get("message")
            .or_else(|| json_val.get("error"))
            .or_else(|| json_val.get("detail"))
            .and_then(|v| v.as_str())
            .map(str::trim)
            .filter(|s| !s.is_empty())
        {
            return format!("HTTP {}: {}", status_code, msg);
        }
    }
    if trimmed.is_empty() {
        format!("HTTP {}", status_code)
    } else {
        format!("HTTP {}: {}", status_code, trimmed)
    }
}

#[tauri::command]
async fn call_core_api(endpoint: String, payload: serde_json::Value) -> Result<serde_json::Value, String> {
    let validated_endpoint = validate_core_api_endpoint(&endpoint)?;
    tauri::async_runtime::spawn_blocking(move || -> Result<serde_json::Value, String> {
        use std::io::{Read, Write};
        use std::net::{SocketAddr, TcpStream};
        use std::time::Duration;

        let addr = SocketAddr::from(([127, 0, 0, 1], 48123));
        let ep = validated_endpoint.as_str();
        let read_timeout_ms = if ep.starts_with("server/backend_action")
            || ep.starts_with("server_backend_action")
        {
            420000
        } else if ep.starts_with("backend/")
            || matches!(
                ep,
                "backend_profiles" | "backend_route_state" | "backend_config"
            )
        {
            5000
        } else if matches!(
            ep,
            "choose_log_folder"
                | "choose_folder"
                | "save_log_as"
                | "execute_backup_dialog"
                | "execute_restore_dialog"
                | "dialog_configure_local_syncthing"
                | "dialog_configure_server_syncthing"
                | "add_server"
                | "edit_server"
                | "delete_server"
                | "add_route"
                | "edit_route"
                | "delete_route"
                | "add_profile"
                | "edit_profile"
                | "delete_profile"
                | "config_credentials"
        ) {
            300000
        } else if ep == "download_and_install_update" || ep == "install_update_from_zip" {
            900000
        } else if matches!(
            ep,
            "instabox/smart_reset"
                | "instabox/sync"
                | "vms/migrate"
                | "easytier/start"
                | "wizard/verify_zimaos"
        ) {
            180000
        } else {
            60000
        };

        let body = serde_json::to_string(&payload).unwrap_or_else(|_| "{}".to_string());
        let mut core_token = resolve_core_api_token();

        for attempt in 0..2 {
            let mut stream = TcpStream::connect_timeout(&addr, Duration::from_millis(2000))
                .map_err(|e| format!("Gagal terhubung ke Core Service (127.0.0.1:48123): {}", e))?;
            stream.set_read_timeout(Some(Duration::from_millis(read_timeout_ms))).ok();
            stream.set_write_timeout(Some(Duration::from_millis(15000))).ok();

            let req = format!(
                "POST /api/{} HTTP/1.1\r\nHost: 127.0.0.1:48123\r\nContent-Type: application/json\r\nX-MyServer-Core-Token: {}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
                ep,
                core_token,
                body.len(),
                body
            );

            stream.write_all(req.as_bytes()).map_err(|e| e.to_string())?;

            let mut response_bytes = Vec::new();
            stream.read_to_end(&mut response_bytes).map_err(|e| e.to_string())?;

            let response_str = String::from_utf8_lossy(&response_bytes);
            if let Some(pos) = response_str.find("\r\n\r\n") {
                let headers_str = &response_str[..pos];
                let json_str = &response_str[pos + 4..];
                let status_code = headers_str
                    .lines()
                    .next()
                    .and_then(|l| l.split_whitespace().nth(1))
                    .and_then(|c| c.parse::<u16>().ok())
                    .unwrap_or(200);

                if status_code == 401
                    && attempt == 0
                    && !CORE_SPAWNED_BY_TAURI.load(Ordering::SeqCst)
                {
                    if let Some(fresh_token) = read_orphan_core_token_file() {
                        if fresh_token != core_token {
                            trace_log("call_core_api: orphan 401, retrying with refreshed core.token");
                            core_token = fresh_token;
                            continue;
                        }
                    }
                }

                if status_code >= 400 {
                    return Err(format_core_http_error(status_code, json_str));
                }

                let json_val: serde_json::Value = serde_json::from_str(json_str)
                    .map_err(|e| format!("Gagal mem-parsing JSON: {} (Konten: {})", e, json_str))?;
                return Ok(json_val);
            } else {
                return Err("Format respons HTTP dari Core Service tidak valid".to_string());
            }
        }
        Err("Gagal memanggil Core Service".to_string())
    })
    .await
    .map_err(|e| format!("Core API task gagal dijalankan: {}", e))?
}

fn restore_or_present_window(app: &AppHandle, win: &WebviewWindow) {
    let wizard_active = app.state::<wizard_state::WizardWindowState>().is_active();
    if wizard_active {
        focus_existing_wizard_window(win);
    } else {
        let _ = win.eval("window.dispatchEvent(new CustomEvent('myserver:reset-home'));");
        apply_position_above_taskbar(win);
    }
}

#[derive(Default)]
pub struct ShareWindowState(std::sync::Mutex<Option<serde_json::Value>>);

#[derive(Debug, Clone, PartialEq, Eq)]
enum ShareCliAction {
    Share(String),
    QuickShare(String),
}

fn sanitize_cli_share_path(raw: &str) -> Option<String> {
    let mut s = raw.trim().to_string();
    if s.is_empty() {
        return None;
    }
    while s.len() >= 2 && s.starts_with('"') && s.ends_with('"') {
        s = s[1..s.len() - 1].trim().to_string();
    }
    let bytes = s.as_bytes();
    let is_drive_prefixed = bytes.len() >= 3 && bytes[0].is_ascii_alphabetic() && bytes[1] == b':';
    let is_unc_prefixed = s.starts_with("\\\\") && s.len() >= 5;
    if (is_drive_prefixed || is_unc_prefixed) && s.ends_with("\\\"") {
        s.pop();
    } else if (is_drive_prefixed || is_unc_prefixed)
        && s.ends_with('"')
        && !s[..s.len() - 1].contains('"')
    {
        s.pop();
        s.push('\\');
    }
    let trimmed = s.trim().to_string();
    if trimmed.is_empty() {
        None
    } else {
        Some(trimmed)
    }
}

fn parse_share_cli_action(args: &[String]) -> Option<ShareCliAction> {
    let mut i = 0;
    while i < args.len() {
        let arg = args[i].trim();
        if let Some(val) = arg.strip_prefix("--quick-share=") {
            return sanitize_cli_share_path(val).map(ShareCliAction::QuickShare);
        }
        if arg == "--quick-share" {
            let next = args.get(i + 1).map(|s| s.as_str()).unwrap_or("");
            return sanitize_cli_share_path(next).map(ShareCliAction::QuickShare);
        }
        if let Some(val) = arg.strip_prefix("--share=") {
            return sanitize_cli_share_path(val).map(ShareCliAction::Share);
        }
        if arg == "--share" {
            let next = args.get(i + 1).map(|s| s.as_str()).unwrap_or("");
            return sanitize_cli_share_path(next).map(ShareCliAction::Share);
        }
        i += 1;
    }
    None
}

fn open_or_focus_share_window(
    app: &AppHandle,
    target_json: serde_json::Value,
) -> Result<(), String> {
    {
        let state = app.state::<ShareWindowState>();
        let mut guard = state.0.lock().unwrap_or_else(|e| e.into_inner());
        *guard = Some(target_json.clone());
    }

    if let Some(wv) = app.get_webview_window("share-window") {
        let json_str = serde_json::to_string(&target_json)
            .map_err(|e| format!("Gagal serialisasi target share: {}", e))?;
        let _ = wv.eval(&format!(
            "window.dispatchEvent(new CustomEvent('myserver:share-target', {{ detail: {} }}));",
            json_str
        ));
        let _ = wv.unminimize();
        let _ = wv.show();
        let _ = wv.set_focus();
        return Ok(());
    }

    let win = match WebviewWindowBuilder::new(
        app,
        "share-window",
        WebviewUrl::App("index.html?window=share".into()),
    )
    .title("Share via MyServer")
    .inner_size(400.0, 560.0)
    .resizable(false)
    .decorations(false)
    .transparent(true)
    .shadow(false)
    .always_on_top(false)
    .center()
    .build()
    {
        Ok(w) => w,
        Err(e) => {
            let state = app.state::<ShareWindowState>();
            let mut guard = state.0.lock().unwrap_or_else(|e| e.into_inner());
            *guard = None;
            return Err(format!("Gagal membuka share-window: {}", e));
        }
    };

    set_window_taskbar_icon(&win);
    let _ = win.show();
    let _ = win.set_focus();
    Ok(())
}

async fn wait_for_core_service_ready(max_wait_ms: u64) -> bool {
    tauri::async_runtime::spawn_blocking(move || -> bool {
        use std::io::{Read, Write};
        use std::net::{SocketAddr, TcpStream};
        use std::time::{Duration, Instant};

        let addr = SocketAddr::from(([127, 0, 0, 1], 48123));
        let deadline = Instant::now() + Duration::from_millis(max_wait_ms);
        loop {
            if let Ok(mut stream) = TcpStream::connect_timeout(&addr, Duration::from_millis(300)) {
                let _ = stream.set_read_timeout(Some(Duration::from_millis(500)));
                let _ = stream.set_write_timeout(Some(Duration::from_millis(500)));
                let req = "GET /api/ping HTTP/1.1\r\nHost: 127.0.0.1:48123\r\nConnection: close\r\n\r\n";
                if stream.write_all(req.as_bytes()).is_ok() {
                    let mut buf = [0u8; 256];
                    if let Ok(n) = stream.read(&mut buf) {
                        let head = String::from_utf8_lossy(&buf[..n]);
                        if head.starts_with("HTTP/1.1 200") || head.starts_with("HTTP/1.0 200") {
                            return true;
                        }
                    }
                }
            }
            if Instant::now() >= deadline {
                return false;
            }
            std::thread::sleep(Duration::from_millis(200));
        }
    })
    .await
    .unwrap_or(false)
}

fn build_local_share_fallback(path: &str, code: &str, message: &str) -> serde_json::Value {
    let clean = path.trim().trim_matches('"');
    let p = std::path::Path::new(clean);
    let is_dir = p.is_dir();
    let basename = p
        .file_name()
        .map(|s| s.to_string_lossy().to_string())
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| clean.to_string());
    serde_json::json!({
        "server_id": "",
        "server_name": "Local",
        "disk_name": "",
        "share_name": "",
        "canonical_rel": clean,
        "basename": basename,
        "is_dir": is_dir,
        "is_local_only": true,
        "raw_path": clean,
        "resolve_error_code": code,
        "resolve_error_message": message,
    })
}

async fn handle_share_cli_action(
    app: AppHandle,
    action: ShareCliAction,
    wait_for_core: bool,
) {
    if wait_for_core {
        let ready = wait_for_core_service_ready(15000).await;
        if !ready {
            trace_log("handle_share_cli_action: Core Service not ready within 15000ms");
            if let ShareCliAction::Share(path) = action {
                let fallback = build_local_share_fallback(
                    &path,
                    "CORE_NOT_READY",
                    "MyServer Core Service did not respond in time.",
                );
                let _ = open_or_focus_share_window(&app, fallback);
            }
            return;
        }
    }

    match action {
        ShareCliAction::Share(path) => {
            trace_log(&format!("handle_share_cli_action: Share path={}", path));
            match call_core_api(
                "shares/resolve".to_string(),
                serde_json::json!({ "path": path, "notify_on_error": false }),
            )
            .await
            {
                Ok(res) => {
                    let ok = res.get("ok").and_then(|v| v.as_bool()).unwrap_or(false);
                    if ok {
                        if let Some(target) = res.get("target").filter(|v| v.is_object()) {
                            if let Err(e) = open_or_focus_share_window(&app, target.clone()) {
                                trace_log(&format!("open_or_focus_share_window error: {}", e));
                            }
                        } else {
                            trace_log("shares/resolve ok=true but target object missing");
                            let fallback = build_local_share_fallback(
                                &path,
                                "INVALID_TARGET",
                                "Share target metadata was missing.",
                            );
                            let _ = open_or_focus_share_window(&app, fallback);
                        }
                    } else {
                        let code = res.get("code").and_then(|v| v.as_str()).unwrap_or("LOCAL_DRIVE");
                        let msg = res
                            .get("message")
                            .and_then(|v| v.as_str())
                            .unwrap_or("Only files on MyServer drives support share links.");
                        trace_log(&format!("shares/resolve non-SMB ({}) -> opening unified ShareWindow", code));
                        let fallback = build_local_share_fallback(&path, code, msg);
                        if let Err(e) = open_or_focus_share_window(&app, fallback) {
                            trace_log(&format!("open_or_focus_share_window fallback error: {}", e));
                        }
                    }
                }
                Err(e) => {
                    trace_log(&format!("shares/resolve call_core_api error: {}", e));
                    let fallback = build_local_share_fallback(&path, "BACKEND_OFFLINE", &e);
                    let _ = open_or_focus_share_window(&app, fallback);
                }
            }
        }
        ShareCliAction::QuickShare(path) => {
            trace_log(&format!("handle_share_cli_action: QuickShare path={}", path));
            if let Err(e) = call_core_api(
                "shares/quick".to_string(),
                serde_json::json!({ "path": path }),
            )
            .await
            {
                trace_log(&format!("shares/quick call_core_api error: {}", e));
            }
        }
    }
}

#[tauri::command]
async fn open_share_window(app: AppHandle, target: serde_json::Value) -> Result<(), String> {
    open_or_focus_share_window(&app, target)
}

#[tauri::command]
fn close_share_window(app: AppHandle) -> Result<(), String> {
    {
        let state = app.state::<ShareWindowState>();
        let mut guard = state.0.lock().unwrap_or_else(|e| e.into_inner());
        *guard = None;
    }
    if let Some(wv) = app.get_webview_window("share-window") {
        wv.close()
            .map_err(|e| format!("Gagal menutup share-window: {}", e))?;
    }
    Ok(())
}

#[tauri::command]
fn get_share_window_target(app: AppHandle) -> Option<serde_json::Value> {
    let state = app.state::<ShareWindowState>();
    let guard = state.0.lock().unwrap_or_else(|e| e.into_inner());
    guard.clone()
}

#[derive(Default)]
pub struct TransferWindowState(std::sync::Mutex<Option<serde_json::Value>>);

#[derive(Debug, Clone, PartialEq, Eq)]
enum ExplorerTransferCliAction {
    Copy(String),
    Paste(String),
    SendMobile(String),
}

fn parse_explorer_cli_action(args: &[String]) -> Option<ExplorerTransferCliAction> {
    let mut i = 0;
    while i < args.len() {
        let arg = args[i].trim();
        if let Some(val) = arg.strip_prefix("--explorer-copy=") {
            return sanitize_cli_share_path(val).map(ExplorerTransferCliAction::Copy);
        }
        if arg == "--explorer-copy" {
            let next = args.get(i + 1).map(|s| s.as_str()).unwrap_or("");
            return sanitize_cli_share_path(next).map(ExplorerTransferCliAction::Copy);
        }
        if let Some(val) = arg.strip_prefix("--explorer-paste=") {
            return sanitize_cli_share_path(val).map(ExplorerTransferCliAction::Paste);
        }
        if arg == "--explorer-paste" {
            let next = args.get(i + 1).map(|s| s.as_str()).unwrap_or("");
            return sanitize_cli_share_path(next).map(ExplorerTransferCliAction::Paste);
        }
        if let Some(val) = arg.strip_prefix("--send-mobile=") {
            return sanitize_cli_share_path(val).map(ExplorerTransferCliAction::SendMobile);
        }
        if arg == "--send-mobile" {
            let next = args.get(i + 1).map(|s| s.as_str()).unwrap_or("");
            return sanitize_cli_share_path(next).map(ExplorerTransferCliAction::SendMobile);
        }
        i += 1;
    }
    None
}

fn open_or_focus_transfer_window(
    app: &AppHandle,
    state_json: serde_json::Value,
) -> Result<(), String> {
    {
        let state = app.state::<TransferWindowState>();
        let mut guard = state.0.lock().unwrap_or_else(|e| e.into_inner());
        *guard = Some(state_json.clone());
    }

    if let Some(wv) = app.get_webview_window("transfer-window") {
        let json_str = serde_json::to_string(&state_json)
            .map_err(|e| format!("Gagal serialisasi state transfer: {}", e))?;
        let _ = wv.eval(&format!(
            "window.dispatchEvent(new CustomEvent('myserver:transfer-event', {{ detail: {} }}));",
            json_str
        ));
        let _ = wv.unminimize();
        let _ = wv.show();
        let _ = wv.set_focus();
        return Ok(());
    }

    let win = match WebviewWindowBuilder::new(
        app,
        "transfer-window",
        WebviewUrl::App("index.html?window=transfer".into()),
    )
    .title("MyServer Transfer")
    .inner_size(400.0, 560.0)
    .resizable(false)
    .decorations(false)
    .transparent(true)
    .shadow(false)
    .always_on_top(false)
    .center()
    .build()
    {
        Ok(w) => w,
        Err(e) => {
            let state = app.state::<TransferWindowState>();
            let mut guard = state.0.lock().unwrap_or_else(|e| e.into_inner());
            *guard = None;
            return Err(format!("Gagal membuka transfer-window: {}", e));
        }
    };

    set_window_taskbar_icon(&win);
    let _ = win.show();
    let _ = win.set_focus();
    Ok(())
}

async fn handle_explorer_transfer_cli_action(
    app: AppHandle,
    action: ExplorerTransferCliAction,
    wait_for_core: bool,
) {
    if wait_for_core {
        let ready = wait_for_core_service_ready(15000).await;
        if !ready {
            trace_log("handle_explorer_transfer_cli_action: Core Service not ready within 15000ms");
            return;
        }
    }

    let (endpoint, payload, send_mobile_path) = match action {
        ExplorerTransferCliAction::Copy(path) => (
            "transfer/copy".to_string(),
            serde_json::json!({ "source": "context_menu", "paths": [path] }),
            None,
        ),
        ExplorerTransferCliAction::Paste(path) => (
            "transfer/paste".to_string(),
            serde_json::json!({ "source": "context_menu", "dest_path": path }),
            None,
        ),
        ExplorerTransferCliAction::SendMobile(path) => {
            let p_clone = path.clone();
            (
                "mobile_share/send".to_string(),
                serde_json::json!({ "path": path }),
                Some(p_clone),
            )
        }
    };

    match call_core_api(endpoint.clone(), payload).await {
        Ok(res) => {
            if res.get("ui_action").and_then(|v| v.as_str()) == Some("open_transfer_window") {
                if let Err(e) = open_or_focus_transfer_window(&app, res) {
                    trace_log(&format!("open_or_focus_transfer_window error: {}", e));
                }
            } else if let Some(path) = send_mobile_path {
                let err_msg = res
                    .get("error")
                    .or_else(|| res.get("message"))
                    .and_then(|v| v.as_str())
                    .unwrap_or("Failed to send item to Mobile.");
                let fallback = build_local_share_fallback(&path, "MOBILE_SHARE_FAILED", err_msg);
                let _ = open_or_focus_share_window(&app, fallback);
            }
        }
        Err(e) => {
            trace_log(&format!("{} call_core_api error: {}", endpoint, e));
            if let Some(path) = send_mobile_path {
                let fallback = build_local_share_fallback(&path, "MOBILE_SHARE_FAILED", &e);
                let _ = open_or_focus_share_window(&app, fallback);
            }
        }
    }
}

fn start_explorer_hook_worker(app: AppHandle) {
    let app_viewer = app.clone();
    let mut last_trigger: Option<(explorer_hook::ExplorerHotkeyAction, isize, std::time::Instant)> =
        None;
    explorer_hook::start_explorer_hook_with_logger(
        move |ev| {
            let now = std::time::Instant::now();
            if let Some((prev_action, prev_hwnd, prev_at)) = last_trigger {
                if prev_action == ev.action
                    && prev_hwnd == ev.fg_hwnd
                    && now.duration_since(prev_at) < std::time::Duration::from_millis(300)
                {
                    return;
                }
            }
            last_trigger = Some((ev.action, ev.fg_hwnd, now));
            trace_log(&format!(
                "explorer_hook triggered: action={:?} fg_hwnd={} top_tab_hwnd={}",
                ev.action, ev.fg_hwnd, ev.top_tab_hwnd
            ));

            let app_clone = app.clone();
            let (endpoint, payload) = match ev.action {
                explorer_hook::ExplorerHotkeyAction::Copy => (
                    "transfer/copy".to_string(),
                    serde_json::json!({
                        "source": "hotkey",
                        "fg_hwnd": ev.fg_hwnd,
                        "top_tab_hwnd": ev.top_tab_hwnd,
                    }),
                ),
                explorer_hook::ExplorerHotkeyAction::Paste => (
                    "transfer/paste".to_string(),
                    serde_json::json!({
                        "source": "hotkey",
                        "fg_hwnd": ev.fg_hwnd,
                        "top_tab_hwnd": ev.top_tab_hwnd,
                    }),
                ),
            };

            tauri::async_runtime::spawn(async move {
                match call_core_api(endpoint.clone(), payload).await {
                    Ok(res) => {
                        trace_log(&format!("hotkey {} core response: {}", endpoint, res));
                        if res.get("ui_action").and_then(|v| v.as_str())
                            == Some("open_transfer_window")
                        {
                            if let Err(e) = open_or_focus_transfer_window(&app_clone, res) {
                                trace_log(&format!("open_or_focus_transfer_window error: {}", e));
                            }
                        }
                    }
                    Err(e) => {
                        trace_log(&format!("hotkey {} call_core_api error: {}", endpoint, e));
                    }
                }
            });
        },
        |msg| trace_log(msg),
    );

    explorer_hook::set_viewer_hook_handler(move |ev| {
        if let explorer_hook::ViewerHookAction::Status(ref status_msg) = ev.action {
            trace_log(status_msg);
            screen_supervisor::push_external_log(&app_viewer, "hook", status_msg);
            return;
        }
        if let explorer_hook::ViewerHookAction::Diag {
            kind,
            n_code,
            vk_code,
            scan_code,
            w_param,
            flags,
            fg_hwnd,
            target_hwnd,
            cursor_hwnd,
            matched_fg,
            blocked,
        } = ev.action
        {
            let diag_msg = format!(
                "viewer_hook_diag: k={} nc={} vk=0x{:x} sc=0x{:x} wp=0x{:x} flags=0x{:x} fg={} cursor={} target={} match={} blocked={}",
                kind,
                n_code,
                vk_code,
                scan_code,
                w_param,
                flags,
                explorer_hook::describe_hwnd(fg_hwnd),
                explorer_hook::describe_hwnd(cursor_hwnd),
                explorer_hook::describe_hwnd(target_hwnd),
                matched_fg,
                blocked,
            );
            trace_log(&diag_msg);
            screen_supervisor::push_external_log(&app_viewer, "hook", &diag_msg);
            return;
        }
        let detail = match ev.action {
            explorer_hook::ViewerHookAction::ShortcutQuit => serde_json::json!({
                "kind": "shortcut",
                "action": "quit",
            }),
            explorer_hook::ViewerHookAction::ShortcutToggleLock => serde_json::json!({
                "kind": "shortcut",
                "action": "toggle_lock",
            }),
            explorer_hook::ViewerHookAction::ShortcutToggleFullscreen => serde_json::json!({
                "kind": "shortcut",
                "action": "toggle_fullscreen",
            }),
            explorer_hook::ViewerHookAction::ShortcutToggleHud => serde_json::json!({
                "kind": "shortcut",
                "action": "toggle_hud",
            }),
            explorer_hook::ViewerHookAction::ReleaseAll => serde_json::json!({
                "kind": "release_all",
            }),
            explorer_hook::ViewerHookAction::KeyScancode {
                scancode,
                pressed,
                extended,
            } => serde_json::json!({
                "kind": "key",
                "scancode": scancode,
                "pressed": pressed,
                "extended": extended,
            }),
            explorer_hook::ViewerHookAction::Diag { .. }
            | explorer_hook::ViewerHookAction::Status(_) => return,
        };
        let target_label = if ev.window_label.trim().is_empty() {
            "screen-viewer"
        } else {
            ev.window_label.as_str()
        };
        if let Some(wv) = app_viewer
            .get_webview_window(target_label)
            .or_else(|| app_viewer.get_webview_window("screen-viewer"))
        {
            if let Ok(detail_json) = serde_json::to_string(&detail) {
                let _ = wv.eval(&format!(
                    "window.dispatchEvent(new CustomEvent('myserver:viewer-hook-event', {{ detail: {} }}));",
                    detail_json
                ));
            }
        }
    });
}

#[tauri::command]
async fn open_transfer_window(app: AppHandle, state: serde_json::Value) -> Result<(), String> {
    open_or_focus_transfer_window(&app, state)
}

#[tauri::command]
fn close_transfer_window(app: AppHandle) -> Result<(), String> {
    {
        let state = app.state::<TransferWindowState>();
        let mut guard = state.0.lock().unwrap_or_else(|e| e.into_inner());
        *guard = None;
    }
    if let Some(wv) = app.get_webview_window("transfer-window") {
        wv.close()
            .map_err(|e| format!("Gagal menutup transfer-window: {}", e))?;
    }
    Ok(())
}

#[tauri::command]
fn get_transfer_window_state(app: AppHandle) -> Option<serde_json::Value> {
    let state = app.state::<TransferWindowState>();
    let guard = state.0.lock().unwrap_or_else(|e| e.into_inner());
    guard.clone()
}

pub(crate) async fn call_core_api_json(
    endpoint: &str,
    payload: serde_json::Value,
) -> Result<serde_json::Value, String> {
    call_core_api(endpoint.to_string(), payload).await
}

#[derive(Debug, Clone, serde::Serialize, serde::Deserialize)]
pub struct BackendWindowBounds {
    pub width: f64,
    pub height: f64,
    pub x: Option<f64>,
    pub y: Option<f64>,
    #[serde(default)]
    pub maximized: bool,
}

impl Default for BackendWindowBounds {
    fn default() -> Self {
        Self {
            width: 1280.0,
            height: 820.0,
            x: None,
            y: None,
            maximized: false,
        }
    }
}

pub struct BackendWindowBoundsState(std::sync::Mutex<BackendWindowBounds>);

impl Default for BackendWindowBoundsState {
    fn default() -> Self {
        Self(std::sync::Mutex::new(load_backend_window_bounds()))
    }
}

fn backend_window_bounds_path() -> Option<std::path::PathBuf> {
    if let Ok(custom_dir) = std::env::var("MYSERVER_DATA_DIR") {
        let trimmed = custom_dir.trim();
        if !trimmed.is_empty() {
            return Some(std::path::PathBuf::from(trimmed).join("backend_window_bounds.json"));
        }
    }
    #[cfg(target_os = "windows")]
    {
        std::env::var("LOCALAPPDATA")
            .ok()
            .map(|p| std::path::PathBuf::from(p).join("MyServer").join("backend_window_bounds.json"))
    }
    #[cfg(not(target_os = "windows"))]
    {
        if let Ok(local_appdata) = std::env::var("LOCALAPPDATA") {
            return Some(
                std::path::PathBuf::from(local_appdata)
                    .join("MyServer")
                    .join("backend_window_bounds.json"),
            );
        }
        std::env::var("HOME").ok().map(|h| {
            std::path::PathBuf::from(h)
                .join(".local")
                .join("share")
                .join("MyServer")
                .join("backend_window_bounds.json")
        })
    }
}

fn clamp_backend_bounds(mut b: BackendWindowBounds) -> BackendWindowBounds {
    b.width = if b.width.is_finite() { b.width.clamp(640.0, 3840.0) } else { 1280.0 };
    b.height = if b.height.is_finite() { b.height.clamp(480.0, 2160.0) } else { 820.0 };
    b.x = b.x.filter(|v| v.is_finite() && *v >= -3200.0 && *v <= 16000.0);
    b.y = b.y.filter(|v| v.is_finite() && *v >= -3200.0 && *v <= 16000.0);
    if b.x.is_none() || b.y.is_none() {
        b.x = None;
        b.y = None;
    }
    b
}

fn load_backend_window_bounds() -> BackendWindowBounds {
    let Some(path) = backend_window_bounds_path() else {
        return BackendWindowBounds::default();
    };
    std::fs::read_to_string(path)
        .ok()
        .and_then(|s| serde_json::from_str::<BackendWindowBounds>(&s).ok())
        .map(clamp_backend_bounds)
        .unwrap_or_default()
}

fn persist_backend_window_bounds(bounds: &BackendWindowBounds) {
    let Some(path) = backend_window_bounds_path() else {
        return;
    };
    if let Some(parent) = path.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    if let Ok(json) = serde_json::to_string_pretty(bounds) {
        let tmp = path.with_extension("json.tmp");
        if std::fs::write(&tmp, json).is_ok() {
            let _ = std::fs::rename(&tmp, &path);
        }
    }
}

fn snapshot_backend_window_bounds(window: &WebviewWindow, persist: bool) {
    if window.is_minimized().unwrap_or(false) {
        if persist {
            let state = window.app_handle().state::<BackendWindowBoundsState>();
            let cur = state.0.lock().unwrap_or_else(|e| e.into_inner()).clone();
            persist_backend_window_bounds(&cur);
        }
        return;
    }
    let maximized = window.is_maximized().unwrap_or(false);
    let scale = window.scale_factor().unwrap_or(1.0);
    let updated = {
        let state = window.app_handle().state::<BackendWindowBoundsState>();
        let mut guard = state.0.lock().unwrap_or_else(|e| e.into_inner());
        guard.maximized = maximized;
        if !maximized {
            if let Ok(size) = window.inner_size() {
                let logical = size.to_logical::<f64>(scale);
                if logical.width >= 640.0 && logical.height >= 480.0 {
                    guard.width = logical.width;
                    guard.height = logical.height;
                }
            }
            if let Ok(pos) = window.outer_position() {
                let logical = pos.to_logical::<f64>(scale);
                guard.x = Some(logical.x);
                guard.y = Some(logical.y);
            }
        }
        *guard = clamp_backend_bounds(guard.clone());
        guard.clone()
    };
    if persist {
        persist_backend_window_bounds(&updated);
    }
}

fn open_or_focus_backend_window(app: &AppHandle, show_window: bool) -> Result<(), String> {
    if let Some(wv) = app.get_webview_window("backend-window") {
        if show_window {
            let _ = wv.unminimize();
            let _ = wv.show();
            let _ = wv.set_focus();
        }
        return Ok(());
    }

    let bounds = {
        let state = app.state::<BackendWindowBoundsState>();
        let guard = state.0.lock().unwrap_or_else(|e| e.into_inner());
        clamp_backend_bounds(guard.clone())
    };

    let mut builder = WebviewWindowBuilder::new(
        app,
        "backend-window",
        WebviewUrl::App("backend/index.html".into()),
    )
    .title("MyServer Backend")
    .inner_size(bounds.width, bounds.height)
    .min_inner_size(640.0, 480.0)
    .resizable(true)
    .decorations(true)
    .transparent(false)
    .always_on_top(false)
    .visible(show_window)
    .maximized(bounds.maximized);

    let is_on_screen = if let (Some(x), Some(y)) = (bounds.x, bounds.y) {
        app.available_monitors()
            .ok()
            .map(|mons| {
                mons.iter().any(|mon| {
                    let scale = mon.scale_factor();
                    let mp = mon.position().to_logical::<f64>(scale);
                    let ms = mon.size().to_logical::<f64>(scale);
                    x >= mp.x - 100.0
                        && y >= mp.y - 40.0
                        && x < mp.x + ms.width - 80.0
                        && y < mp.y + ms.height - 60.0
                })
            })
            .unwrap_or(false)
    } else {
        false
    };
    if is_on_screen {
        if let (Some(x), Some(y)) = (bounds.x, bounds.y) {
            builder = builder.position(x, y);
        }
    } else {
        builder = builder.center();
    }

    let win = builder
        .build()
        .map_err(|e| format!("Gagal membuka backend-window: {}", e))?;
    set_window_taskbar_icon(&win);
    if show_window {
        let _ = win.unminimize();
        let _ = win.show();
        let _ = win.set_focus();
    }
    Ok(())
}

#[tauri::command]
async fn open_backend_window(app: AppHandle) -> Result<(), String> {
    let proxy = app.state::<backend_proxy::BackendProxyState>().inner().clone();
    let _ = proxy.refresh_profiles_from_core().await;
    open_or_focus_backend_window(&app, true)
}

#[derive(Default)]
pub struct BackendPendingIntentState(std::sync::Mutex<Option<serde_json::Value>>);

#[derive(Default)]
pub struct AllowedScanDirsState(std::sync::Mutex<std::collections::HashSet<std::path::PathBuf>>);

fn store_backend_pending_intent(app: &AppHandle, intent: &serde_json::Value) {
    let action = intent
        .get("action")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .trim();
    if action == "focus" {
        return;
    }
    let state = app.state::<BackendPendingIntentState>();
    let mut guard = state.0.lock().unwrap_or_else(|e| e.into_inner());
    *guard = Some(intent.clone());
}

#[tauri::command]
fn take_backend_open_intent(app: AppHandle) -> Option<serde_json::Value> {
    let state = app.state::<BackendPendingIntentState>();
    let mut guard = state.0.lock().unwrap_or_else(|e| e.into_inner());
    guard.take()
}

#[tauri::command]
async fn open_backend_window_with_intent(
    app: AppHandle,
    intent: serde_json::Value,
) -> Result<(), String> {
    let proxy = app.state::<backend_proxy::BackendProxyState>().inner().clone();
    let _ = proxy.refresh_profiles_from_core().await;
    store_backend_pending_intent(&app, &intent);
    open_or_focus_backend_window(&app, true)?;
    backend_proxy::emit_backend_open_intent(&app, &intent);
    Ok(())
}

fn start_backend_intent_worker(app: AppHandle) {
    tauri::async_runtime::spawn(async move {
        let mut delay_ms: u64 = 800;
        loop {
            tokio::time::sleep(std::time::Duration::from_millis(delay_ms)).await;
            let res = match call_core_api(
                "backend/pending_intents".to_string(),
                serde_json::json!({}),
            )
            .await
            {
                Ok(v) => v,
                Err(_) => {
                    delay_ms = delay_ms.saturating_mul(2).min(10000);
                    continue;
                }
            };
            let Some(arr) = res.get("intents").and_then(|v| v.as_array()) else {
                delay_ms = (delay_ms.saturating_mul(3) / 2).min(5000);
                continue;
            };
            if arr.is_empty() {
                delay_ms = (delay_ms.saturating_mul(3) / 2).min(5000);
                continue;
            }
            delay_ms = 800;
            let proxy = app.state::<backend_proxy::BackendProxyState>().inner().clone();
            let _ = proxy.refresh_profiles_from_core().await;
            for intent in arr {
                let action = intent.get("action").and_then(|v| v.as_str()).unwrap_or("");
                if action != "focus" {
                    store_backend_pending_intent(&app, intent);
                }
                let _ = open_or_focus_backend_window(&app, true);
                if action != "focus" {
                    backend_proxy::emit_backend_open_intent(&app, intent);
                }
            }
        }
    });
}

#[tauri::command]
fn hide_backend_window(app: AppHandle) -> Result<(), String> {
    if let Some(wv) = app.get_webview_window("backend-window") {
        snapshot_backend_window_bounds(&wv, true);
        let _ = wv.hide();
    }
    Ok(())
}

fn decode_base64_bytes(input: &str) -> Result<Vec<u8>, String> {
    fn val(b: u8) -> Option<u8> {
        match b {
            b'A'..=b'Z' => Some(b - b'A'),
            b'a'..=b'z' => Some(b - b'a' + 26),
            b'0'..=b'9' => Some(b - b'0' + 52),
            b'+' => Some(62),
            b'/' => Some(63),
            _ => None,
        }
    }

    let cleaned: Vec<u8> = input
        .bytes()
        .filter(|b| !matches!(b, b'\r' | b'\n' | b' ' | b'\t'))
        .collect();
    if cleaned.is_empty() {
        return Ok(Vec::new());
    }
    if cleaned.len() % 4 != 0 {
        return Err("Invalid base64 length".to_string());
    }

    let mut out = Vec::with_capacity((cleaned.len() / 4) * 3);
    for (idx, chunk) in cleaned.chunks_exact(4).enumerate() {
        let is_last = idx + 1 == cleaned.len() / 4;
        let pad1 = chunk[2] == b'=';
        let pad2 = chunk[3] == b'=';
        if (pad1 && !pad2) || ((pad1 || pad2) && !is_last) {
            return Err("Invalid base64 padding".to_string());
        }
        let a = val(chunk[0]).ok_or_else(|| "Invalid base64 character".to_string())?;
        let b = val(chunk[1]).ok_or_else(|| "Invalid base64 character".to_string())?;
        out.push((a << 2) | (b >> 4));
        if !pad1 {
            let c = val(chunk[2]).ok_or_else(|| "Invalid base64 character".to_string())?;
            out.push((b << 4) | (c >> 2));
            if !pad2 {
                let d = val(chunk[3]).ok_or_else(|| "Invalid base64 character".to_string())?;
                out.push((c << 6) | d);
            }
        }
    }
    Ok(out)
}

fn resolve_default_desktop_scan_dir() -> std::path::PathBuf {
    #[cfg(target_os = "windows")]
    {
        if let Ok(profile) = std::env::var("USERPROFILE") {
            let trimmed = profile.trim();
            if !trimmed.is_empty() {
                return std::path::PathBuf::from(trimmed)
                    .join("Documents")
                    .join("MyServer Scans");
            }
        }
    }
    #[cfg(not(target_os = "windows"))]
    {
        if let Ok(home) = std::env::var("HOME") {
            let trimmed = home.trim();
            if !trimmed.is_empty() {
                return std::path::PathBuf::from(trimmed)
                    .join("Documents")
                    .join("MyServer Scans");
            }
        }
    }
    std::env::temp_dir().join("MyServer Scans")
}

fn sanitize_desktop_filename(raw: &str) -> String {
    let base = raw
        .rsplit(|c| c == '/' || c == '\\')
        .next()
        .unwrap_or(raw);
    let mut clean: String = base
        .chars()
        .map(|c| {
            if c.is_control() || matches!(c, '<' | '>' | ':' | '"' | '/' | '\\' | '|' | '?' | '*') {
                '_'
            } else {
                c
            }
        })
        .collect();
    clean = clean.trim_matches(|c: char| c == '.' || c.is_whitespace()).to_string();
    if clean.is_empty() || clean == "." || clean == ".." {
        return "Scan.pdf".to_string();
    }
    if clean.chars().count() > 120 {
        if let Some(dot_idx) = clean.rfind('.') {
            let ext = &clean[dot_idx..];
            if ext.len() > 1 && ext.len() <= 10 {
                let stem_budget = 120usize.saturating_sub(ext.chars().count()).max(1);
                let stem: String = clean[..dot_idx].chars().take(stem_budget).collect();
                let stem = stem.trim_end_matches(|c: char| c == '.' || c.is_whitespace());
                let stem_final = if stem.is_empty() { "Scan" } else { stem };
                return format!("{}{}", stem_final, ext);
            }
        }
        clean = clean.chars().take(120).collect();
    }
    clean
}

fn pick_non_colliding_path(dir: &std::path::Path, file_name: &str) -> std::path::PathBuf {
    let safe_name = sanitize_desktop_filename(file_name);
    let candidate = dir.join(&safe_name);
    if !candidate.exists() {
        return candidate;
    }
    let (stem, ext) = match safe_name.rfind('.') {
        Some(idx) if idx > 0 => (&safe_name[..idx], &safe_name[idx..]),
        _ => (safe_name.as_str(), ""),
    };
    for i in 2..=9999 {
        let next = dir.join(format!("{}_{}{}", stem, i, ext));
        if !next.exists() {
            return next;
        }
    }
    let ts = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0);
    dir.join(format!("{}_{}{}", stem, ts, ext))
}

fn validate_desktop_target_dir(dir_path: &str) -> Result<std::path::PathBuf, String> {
    let trimmed = dir_path.trim();
    if trimmed.is_empty() {
        return Ok(resolve_default_desktop_scan_dir());
    }
    let pb = std::path::PathBuf::from(trimmed);
    if !pb.is_absolute() {
        return Err("Folder path must be absolute".to_string());
    }
    if pb.components().any(|c| matches!(c, std::path::Component::ParentDir)) {
        return Err("Folder path must not contain parent traversal".to_string());
    }
    Ok(pb)
}

fn normalize_or_canonicalize_dir(path: &std::path::Path) -> std::path::PathBuf {
    if let Ok(canon) = std::fs::canonicalize(path) {
        return canon;
    }
    let mut cur = path.to_path_buf();
    let mut tail: Vec<std::ffi::OsString> = Vec::new();
    while let Some(name) = cur.file_name().map(|n| n.to_os_string()) {
        if let Some(parent) = cur.parent() {
            tail.push(name);
            cur = parent.to_path_buf();
            if let Ok(mut canon_parent) = std::fs::canonicalize(&cur) {
                for part in tail.into_iter().rev() {
                    canon_parent.push(part);
                }
                return canon_parent;
            }
        } else {
            break;
        }
    }
    path.to_path_buf()
}

fn path_matches_base(candidate: &std::path::Path, base: &std::path::Path) -> bool {
    #[cfg(target_os = "windows")]
    {
        let cand_parts: Vec<String> = candidate
            .components()
            .map(|c| c.as_os_str().to_string_lossy().to_lowercase())
            .collect();
        let base_parts: Vec<String> = base
            .components()
            .map(|c| c.as_os_str().to_string_lossy().to_lowercase())
            .collect();
        cand_parts.len() >= base_parts.len() && cand_parts[..base_parts.len()] == base_parts[..]
    }
    #[cfg(not(target_os = "windows"))]
    {
        candidate == base || candidate.starts_with(base)
    }
}

fn is_scan_dir_allowed(
    candidate: &std::path::Path,
    default_dir: &std::path::Path,
    allowed_picked: &[std::path::PathBuf],
) -> bool {
    if path_matches_base(candidate, default_dir) {
        return true;
    }
    allowed_picked.iter().any(|dir| path_matches_base(candidate, dir))
}

fn validate_allowed_scan_extension(file_name: &str) -> Result<(), String> {
    let ext = std::path::Path::new(file_name)
        .extension()
        .and_then(|e| e.to_str())
        .map(|s| s.to_ascii_lowercase())
        .unwrap_or_default();
    match ext.as_str() {
        "pdf" | "png" | "jpg" | "jpeg" | "webp" => Ok(()),
        _ => Err("Disallowed file extension. Allowed: .pdf, .png, .jpg, .jpeg, .webp".to_string()),
    }
}

#[tauri::command]
fn get_desktop_scan_default_dir() -> Result<String, String> {
    Ok(resolve_default_desktop_scan_dir().to_string_lossy().to_string())
}

#[tauri::command]
async fn pick_desktop_folder(
    app: AppHandle,
    title: Option<String>,
) -> Result<serde_json::Value, String> {
    let dlg_title = title
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| "Choose Scan Folder".to_string());
    let resp = call_core_api_json("choose_folder", serde_json::json!({ "title": dlg_title })).await?;
    let ok = resp.get("success").and_then(|v| v.as_bool()).unwrap_or(false);
    let path = resp
        .get("path")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .trim()
        .to_string();
    if ok && !path.is_empty() {
        if let Ok(validated) = validate_desktop_target_dir(&path) {
            let canon = normalize_or_canonicalize_dir(&validated);
            let state = app.state::<AllowedScanDirsState>();
            let mut guard = state.0.lock().unwrap_or_else(|e| e.into_inner());
            guard.insert(canon);
        }
    }
    Ok(serde_json::json!({ "ok": ok && !path.is_empty(), "path": path }))
}

#[tauri::command]
async fn save_desktop_base64_file(
    app: AppHandle,
    dir_path: String,
    file_name: String,
    base64_data: String,
) -> Result<serde_json::Value, String> {
    let allowed_dirs: Vec<std::path::PathBuf> = {
        let state = app.state::<AllowedScanDirsState>();
        let guard = state.0.lock().unwrap_or_else(|e| e.into_inner());
        guard.iter().cloned().collect()
    };
    tauri::async_runtime::spawn_blocking(move || -> Result<serde_json::Value, String> {
        use std::io::Write;
        let safe_name = sanitize_desktop_filename(&file_name);
        validate_allowed_scan_extension(&safe_name)?;
        let target_dir = validate_desktop_target_dir(&dir_path)?;
        let canon_default = normalize_or_canonicalize_dir(&resolve_default_desktop_scan_dir());
        let canon_target = normalize_or_canonicalize_dir(&target_dir);
        if !is_scan_dir_allowed(&canon_target, &canon_default, &allowed_dirs) {
            return Err("Destination folder is not allowed. Choose a folder first.".to_string());
        }
        std::fs::create_dir_all(&target_dir)
            .map_err(|e| format!("Failed to create destination folder: {}", e))?;
        let canon_after = normalize_or_canonicalize_dir(&target_dir);
        if !is_scan_dir_allowed(&canon_after, &canon_default, &allowed_dirs) {
            return Err("Destination folder resolved outside allowed directories.".to_string());
        }
        let bytes = decode_base64_bytes(&base64_data)?;
        let final_path = pick_non_colliding_path(&target_dir, &safe_name);
        let final_name = final_path
            .file_name()
            .and_then(|n| n.to_str())
            .unwrap_or("Scan.pdf")
            .to_string();
        let nanos = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        let tmp_path = target_dir.join(format!(".myserver_scan_{}_{}.tmp", std::process::id(), nanos));
        let write_res = (|| -> Result<(), String> {
            let mut f = std::fs::File::create(&tmp_path)
                .map_err(|e| format!("Failed to create temp file: {}", e))?;
            f.write_all(&bytes)
                .map_err(|e| format!("Failed to write file: {}", e))?;
            f.flush()
                .map_err(|e| format!("Failed to flush file: {}", e))?;
            drop(f);
            std::fs::rename(&tmp_path, &final_path)
                .map_err(|e| format!("Failed to finalize file: {}", e))?;
            Ok(())
        })();
        if let Err(err) = write_res {
            let _ = std::fs::remove_file(&tmp_path);
            return Err(err);
        }
        Ok(serde_json::json!({
            "ok": true,
            "path": final_path.to_string_lossy().to_string(),
            "name": final_name,
            "size": bytes.len()
        }))
    })
    .await
    .map_err(|e| format!("Save worker failed: {}", e))?
}

#[tauri::command]
fn open_desktop_folder(dir_path: String) -> Result<bool, String> {
    let mut target = validate_desktop_target_dir(&dir_path)?;
    if target.is_file() {
        if let Some(parent) = target.parent() {
            target = parent.to_path_buf();
        }
    }
    if !target.exists() {
        std::fs::create_dir_all(&target)
            .map_err(|e| format!("Failed to prepare folder: {}", e))?;
    }
    #[cfg(target_os = "windows")]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x08000000;
        std::process::Command::new("explorer")
            .arg(&target)
            .creation_flags(CREATE_NO_WINDOW)
            .spawn()
            .map_err(|e| format!("Failed to open Explorer: {}", e))?;
    }
    #[cfg(target_os = "macos")]
    {
        std::process::Command::new("open")
            .arg(&target)
            .spawn()
            .map_err(|e| format!("Failed to open Finder: {}", e))?;
    }
    #[cfg(all(not(target_os = "windows"), not(target_os = "macos")))]
    {
        std::process::Command::new("xdg-open")
            .arg(&target)
            .spawn()
            .map_err(|e| format!("Failed to open folder: {}", e))?;
    }
    Ok(true)
}

#[tauri::command]
async fn get_backend_bootstrap(app: AppHandle) -> Result<serde_json::Value, String> {
    let proxy = app.state::<backend_proxy::BackendProxyState>().inner().clone();
    let snap = match proxy.refresh_profiles_from_core().await {
        Ok(s) => s,
        Err(_) => proxy.snapshot.read().await.clone(),
    };
    Ok(serde_json::json!({
        "proxy_base_url": proxy.proxy_base_url(),
        "platform": "desktop",
        "active_server_id": snap.active_server_id,
        "login_mode": snap.login_mode,
        "preload_on_startup": snap.preload_on_startup,
        "language": snap.language,
        "theme": snap.theme,
        "device_id": snap.device_id,
        "device_name": snap.device_name,
        "servers": snap.servers,
    }))
}

#[tauri::command]
async fn sync_backend_profiles(
    app: AppHandle,
) -> Result<backend_routes::BackendProfilesSnapshot, String> {
    let proxy = app.state::<backend_proxy::BackendProxyState>().inner().clone();
    proxy.refresh_profiles_from_core().await
}

#[tauri::command]
async fn resolve_active_backend_route(
    app: AppHandle,
    force_leave_lan: Option<bool>,
) -> Result<backend_routes::BackendRouteResolution, String> {
    let proxy = app.state::<backend_proxy::BackendProxyState>().inner().clone();
    proxy
        .resolve_active_route(force_leave_lan.unwrap_or(false))
        .await
}

#[tauri::command]
async fn set_backend_route_preference(
    app: AppHandle,
    server_id: String,
    route_preference: String,
) -> Result<backend_routes::BackendProfilesSnapshot, String> {
    let norm = backend_routes::normalize_route_preference(Some(&route_preference));
    let res = call_core_api_json(
        "backend/config",
        serde_json::json!({
            "server_id": server_id,
            "backend_route_preference": norm,
            "backend_auto_failover": norm == "auto",
        }),
    )
    .await?;
    if res.get("success").and_then(|v| v.as_bool()) == Some(false) {
        return Err(res
            .get("error")
            .and_then(|v| v.as_str())
            .unwrap_or("Gagal memperbarui preferensi rute Backend.")
            .to_string());
    }
    let proxy = app.state::<backend_proxy::BackendProxyState>().inner().clone();
    let _ = proxy.refresh_profiles_from_core().await?;
    let _ = proxy.resolve_active_route(true).await;
    let snap = proxy.snapshot.read().await.clone();
    Ok(snap)
}

#[tauri::command]
async fn update_backend_route_config(
    app: AppHandle,
    payload: serde_json::Value,
) -> Result<backend_routes::BackendProfilesSnapshot, String> {
    let route_fields_changed = payload
        .as_object()
        .map(|obj| {
            [
                "backend_lan_url",
                "backendLanUrl",
                "backend_wan_url",
                "backendWanUrl",
                "backend_route_preference",
                "backendRoutePreference",
                "route_preference",
                "backend_auto_failover",
                "backendAutoFailover",
                "auto_failover",
            ]
            .iter()
            .any(|k| obj.contains_key(*k))
        })
        .unwrap_or(false);
    let res = call_core_api_json("backend/config", payload).await?;
    if res.get("success").and_then(|v| v.as_bool()) == Some(false) {
        return Err(res
            .get("error")
            .and_then(|v| v.as_str())
            .unwrap_or("Gagal memperbarui konfigurasi rute Backend.")
            .to_string());
    }
    let proxy = app.state::<backend_proxy::BackendProxyState>().inner().clone();
    let _ = proxy.refresh_profiles_from_core().await?;
    if route_fields_changed {
        let _ = proxy.resolve_active_route(true).await;
    }
    let snap = proxy.snapshot.read().await.clone();
    Ok(snap)
}

#[tauri::command]
fn set_explorer_hotkey_enabled(enabled: bool) -> Result<bool, String> {
    explorer_hook::set_explorer_hotkey_enabled(enabled);
    Ok(explorer_hook::is_explorer_hotkey_enabled())
}

#[tauri::command]
fn screen_host_status(
    state: tauri::State<'_, screen_supervisor::ScreenSupervisorState>,
) -> screen_supervisor::ScreenHostStatus {
    screen_supervisor::screen_host_status(state)
}

#[tauri::command]
async fn screen_host_start(
    app: AppHandle,
    state: tauri::State<'_, screen_supervisor::ScreenSupervisorState>,
    options: Option<screen_supervisor::ScreenHostStartOptions>,
) -> Result<screen_supervisor::ScreenHostStatus, String> {
    screen_supervisor::screen_host_start(app, state, options).await
}

#[tauri::command]
async fn screen_host_set_always_on(
    app: AppHandle,
    state: tauri::State<'_, screen_supervisor::ScreenSupervisorState>,
    enabled: bool,
    options: Option<screen_supervisor::ScreenHostStartOptions>,
) -> Result<screen_supervisor::ScreenHostStatus, String> {
    screen_supervisor::screen_host_set_always_on(app, state, enabled, options).await
}

#[tauri::command]
fn screen_host_stop(
    app: AppHandle,
    state: tauri::State<'_, screen_supervisor::ScreenSupervisorState>,
) -> Result<screen_supervisor::ScreenHostStatus, String> {
    screen_supervisor::screen_host_stop(app, state)
}

#[tauri::command]
async fn screen_host_generate_pin(
    app: AppHandle,
    state: tauri::State<'_, screen_supervisor::ScreenSupervisorState>,
    request: screen_supervisor::ScreenPinRequest,
) -> Result<serde_json::Value, String> {
    screen_supervisor::screen_host_generate_pin(app, state, request).await
}

#[tauri::command]
fn screen_host_decide_session(
    state: tauri::State<'_, screen_supervisor::ScreenSupervisorState>,
    session_id: String,
    accepted: bool,
    granted_mode: Option<String>,
    reason: Option<String>,
) -> Result<(), String> {
    screen_supervisor::screen_host_decide_session(state, session_id, accepted, granted_mode, reason)
}

#[tauri::command]
fn screen_host_kick_session(
    state: tauri::State<'_, screen_supervisor::ScreenSupervisorState>,
    session_id: Option<String>,
    reason: Option<String>,
) -> Result<(), String> {
    screen_supervisor::screen_host_kick_session(state, session_id, reason)
}

#[tauri::command]
async fn screen_host_list_trusted_peers(app: AppHandle) -> Result<serde_json::Value, String> {
    screen_supervisor::screen_host_list_trusted_peers(app).await
}

#[tauri::command]
async fn screen_host_revoke_trusted_peer(
    app: AppHandle,
    state: tauri::State<'_, screen_supervisor::ScreenSupervisorState>,
    peer_id: i64,
) -> Result<serde_json::Value, String> {
    screen_supervisor::screen_host_revoke_trusted_peer(app, state, peer_id).await
}

#[tauri::command]
async fn open_screen_viewer_window(
    app: AppHandle,
    params: Option<serde_json::Value>,
) -> Result<(), String> {
    screen_supervisor::open_screen_viewer_window(app, params).await
}

#[tauri::command]
fn screen_viewer_set_input_capture(
    window: WebviewWindow,
    enabled: bool,
    fullscreen: Option<bool>,
) -> Result<bool, String> {
    let label = window.label().to_string();
    if label != "screen-viewer" && !label.starts_with("screen-viewer-") {
        return Err("Perintah hanya diizinkan untuk jendela screen-viewer.".to_string());
    }
    #[cfg(target_os = "windows")]
    {
        let hwnd_val = window
            .hwnd()
            .map(|h| h.0 as isize)
            .map_err(|e| format!("Gagal membaca HWND screen-viewer: {e}"))?;
        let focused = window.is_focused().unwrap_or(false);
        let is_fs = fullscreen.unwrap_or_else(|| window.is_fullscreen().unwrap_or(false));
        let fg_val = explorer_hook::foreground_window_hwnd();
        let cap_msg = format!(
            "screen_viewer_set_input_capture: label={} hwnd=0x{:x} enabled={} focused={} fs={} fg={}",
            label,
            hwnd_val,
            enabled,
            focused,
            is_fs,
            explorer_hook::describe_hwnd(fg_val)
        );
        trace_log(&cap_msg);
        screen_supervisor::push_external_log(window.app_handle(), "viewer", &cap_msg);
        explorer_hook::set_viewer_capture_target(hwnd_val, label, enabled, focused, is_fs);
        Ok(enabled)
    }
    #[cfg(not(target_os = "windows"))]
    {
        let _ = (label, enabled, fullscreen);
        Ok(false)
    }
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    #[cfg(target_os = "windows")]
    {
        unsafe {
            std::env::set_var(
                "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS",
                "--disable-background-timer-throttling --disable-renderer-backgrounding --disable-background-media-suspend",
            );
        }
    }
    if std::env::args().any(|a| a == "--elevated-relaunch") {
        // Wait for the non-elevated instance to release the single-instance lock after quit.
        std::thread::sleep(std::time::Duration::from_millis(1200));
    }
    trace_log("app_lib::run entered");
    let app = tauri::Builder::default()
        .manage(wizard_state::WizardWindowState::default())
        .manage(ShareWindowState::default())
        .manage(TransferWindowState::default())
        .manage(BackendWindowBoundsState::default())
        .manage(BackendPendingIntentState::default())
        .manage(AllowedScanDirsState::default())
        .manage(screen_supervisor::ScreenSupervisorState::default())
        .plugin(tauri_plugin_single_instance::init(|app, args, _cwd| {
            trace_log("single_instance callback triggered!");
            if let Some(action) = parse_share_cli_action(&args) {
                let app_handle = app.clone();
                tauri::async_runtime::spawn(handle_share_cli_action(app_handle, action, true));
                return;
            }
            if let Some(action) = parse_explorer_cli_action(&args) {
                let app_handle = app.clone();
                tauri::async_runtime::spawn(handle_explorer_transfer_cli_action(app_handle, action, true));
                return;
            }
            if let Some(win) = app.get_webview_window("main").or_else(|| app.webview_windows().into_values().next()) {
                restore_or_present_window(app, &win);
            } else {
                trace_log("single_instance callback: window 'main' NOT found!");
            }
        }))
        .setup(|app| {
            trace_log("setup hook entered");
            cleanup_stale_webview_locks();
            if cfg!(debug_assertions) {
                app.handle().plugin(
                    tauri_plugin_log::Builder::default()
                        .level(log::LevelFilter::Info)
                        .build(),
                )?;
            }

            // Spawn companion Python core backend if present
            let current_exe = std::env::current_exe().unwrap_or_default();
            let exe_dir = current_exe.parent().unwrap_or_else(|| std::path::Path::new("."));
            let core_candidates = [
                exe_dir.join("myserver-core.exe"),
                exe_dir.join("bin").join("myserver-core.exe"),
                exe_dir.join("_internal").join("myserver-core.exe"),
            ];
            for candidate in &core_candidates {
                if candidate.exists() {
                    let mut cmd = std::process::Command::new(candidate);
                    cmd.arg("--parent-pid").arg(std::process::id().to_string());
                    cmd.current_dir(exe_dir);
                    cmd.env("MYSERVER_CORE_TOKEN", get_or_init_core_token());
                    #[cfg(windows)]
                    {
                        use std::os::windows::process::CommandExt;
                        cmd.creation_flags(0x08000000); // CREATE_NO_WINDOW
                    }
                    match cmd.spawn() {
                        Ok(child) => {
                            CORE_SPAWNED_BY_TAURI.store(true, Ordering::SeqCst);
                            trace_log(&format!("Spawned core child PID: {}", child.id()));
                        }
                        Err(e) => trace_log(&format!("Core spawn error: {}", e)),
                    }
                    break;
                }
            }

            // Create Tray Menu
            let quit_i = MenuItem::with_id(app, "quit", "Keluar MyServer", true, Option::<&str>::None)?;
            let show_i = MenuItem::with_id(app, "show", "Buka Companion", true, Option::<&str>::None)?;
            let menu = Menu::with_items(app, &[&show_i, &quit_i])?;

            // Create Tray Icon with compile-time embedded 32x32 RGBA icon
            static TRAY_RGBA_32: &[u8] = include_bytes!("../icons/32x32.rgba");
            let tray_icon = tauri::image::Image::new(TRAY_RGBA_32, 32, 32);

            let tray_builder = TrayIconBuilder::with_id("main-tray")
                .tooltip(concat!("MyServer v", env!("CARGO_PKG_VERSION"), " Beta"))
                .icon(tray_icon)
                .menu(&menu)
                .show_menu_on_left_click(false);

            let _tray = tray_builder
                .on_menu_event(|app, event| match event.id.as_ref() {
                    "quit" => {
                        trace_log("tray menu: quit");
                        explorer_hook::stop_explorer_hook();
                        screen_supervisor::shutdown_supervisor(app);
                        ALLOW_EXIT.store(true, Ordering::SeqCst);
                        app.exit(0);
                    }
                    "show" => {
                        trace_log("tray menu: show");
                        if let Some(win) = app.get_webview_window("main").or_else(|| app.webview_windows().into_values().next()) {
                            restore_or_present_window(app, &win);
                        }
                    }
                    _ => {}
                })
                .on_tray_icon_event(|tray, event| {
                    if let TrayIconEvent::Click {
                        button: MouseButton::Left,
                        button_state: MouseButtonState::Up,
                        ..
                    } = event
                    {
                        trace_log("tray icon left click");
                        let app = tray.app_handle();
                        let wizard_active = app.state::<wizard_state::WizardWindowState>().is_active();
                        if let Some(win) = app.get_webview_window("main").or_else(|| app.webview_windows().into_values().next()) {
                            if win.is_visible().unwrap_or(false) && !win.is_minimized().unwrap_or(false) {
                                if !wizard_state::should_suppress_home_reset(wizard_active) {
                                    let _ = win.eval("window.dispatchEvent(new CustomEvent('myserver:reset-home'));");
                                }
                                let _ = win.hide();
                            } else {
                                restore_or_present_window(app, &win);
                            }
                        }
                    }
                })
                .build(app)?;

            let main_win = app.get_webview_window("main");
            trace_log(&format!("setup: get_webview_window('main') is_some: {}", main_win.is_some()));

            let cfg_opt = load_config_json();
            let (explicit_flag, has_valid_server_and_creds) = cfg_opt
                .as_ref()
                .map(extract_wizard_startup_flags)
                .unwrap_or((None, false));
            let open_wizard = wizard_state::should_open_wizard_on_startup(
                explicit_flag,
                has_valid_server_and_creds,
            );
            trace_log(&format!(
                "setup: open_wizard={}, explicit_flag={:?}, has_valid_server_and_creds={}",
                open_wizard, explicit_flag, has_valid_server_and_creds
            ));

            let should_auto_open = cfg_opt
                .as_ref()
                .and_then(|val| val.get("auto_open_mini_tray"))
                .and_then(|v| v.as_bool())
                .unwrap_or(true);
            trace_log(&format!("setup: should_auto_open: {}", should_auto_open));

            let explorer_hotkey_enabled = cfg_opt
                .as_ref()
                .and_then(|val| val.get("explorer_hotkey_enabled"))
                .and_then(|v| v.as_bool())
                .unwrap_or(true);
            trace_log(&format!("setup: explorer_hotkey_enabled={}", explorer_hotkey_enabled));
            explorer_hook::set_explorer_hotkey_enabled(explorer_hotkey_enabled);
            start_explorer_hook_worker(app.handle().clone());

            let raw_cli_args: Vec<String> = std::env::args().collect();
            let cli_share_action = parse_share_cli_action(&raw_cli_args);
            let cli_explorer_action = parse_explorer_cli_action(&raw_cli_args);

            if open_wizard {
                app.state::<wizard_state::WizardWindowState>().set_active(true);
                if let Some(win) = main_win.or_else(|| app.webview_windows().into_values().next()) {
                    show_centered_wizard(&win, Some(460.0), Some(560.0));
                }
            } else if should_auto_open && cli_share_action.is_none() && cli_explorer_action.is_none() {
                if let Some(win) = main_win.or_else(|| app.webview_windows().into_values().next()) {
                    apply_position_above_taskbar(&win);
                    let win_clone = win.clone();
                    let app_handle = app.handle().clone();
                    std::thread::spawn(move || {
                        std::thread::sleep(std::time::Duration::from_millis(200));
                        if !app_handle.state::<wizard_state::WizardWindowState>().is_active() {
                            apply_position_above_taskbar(&win_clone);
                        }
                    });
                }
            }

            if let Some(action) = cli_share_action {
                if !open_wizard {
                    let app_handle = app.handle().clone();
                    tauri::async_runtime::spawn(handle_share_cli_action(app_handle, action, true));
                }
            }

            let proxy_state = tauri::async_runtime::block_on(
                backend_proxy::start_local_proxy(app.handle().clone()),
            )
            .map_err(|e| {
                trace_log(&format!("start_local_proxy failed: {}", e));
                std::io::Error::other(e)
            })?;
            app.manage(proxy_state.clone());
            start_backend_intent_worker(app.handle().clone());

            if let Some(action) = cli_explorer_action {
                if !open_wizard {
                    let app_handle = app.handle().clone();
                    tauri::async_runtime::spawn(handle_explorer_transfer_cli_action(
                        app_handle, action, true,
                    ));
                }
            }

            let open_dashboard_on_launch = cfg_opt
                .as_ref()
                .and_then(|val| val.get("open_dashboard_on_launch"))
                .and_then(|v| v.as_bool())
                .unwrap_or(false);
            let preload_backend = cfg_opt
                .as_ref()
                .and_then(|val| val.get("backend_preload_on_startup"))
                .and_then(|v| v.as_bool())
                .unwrap_or(false);
            if (open_dashboard_on_launch || preload_backend) && !open_wizard {
                let app_handle = app.handle().clone();
                let proxy_clone = proxy_state.clone();
                tauri::async_runtime::spawn(async move {
                    if wait_for_core_service_ready(15000).await {
                        let _ = proxy_clone.refresh_profiles_from_core().await;
                        let _ = open_or_focus_backend_window(&app_handle, open_dashboard_on_launch);
                    }
                });
            }

            if screen_supervisor::is_always_on_enabled() && !open_wizard {
                let app_handle = app.handle().clone();
                let proxy_clone = proxy_state.clone();
                tauri::async_runtime::spawn(async move {
                    let _ = wait_for_core_service_ready(15000).await;
                    let _ = proxy_clone.refresh_profiles_from_core().await;
                    screen_supervisor::try_autostart_host(&app_handle).await;
                });
            }

            trace_log("setup hook finished successfully");
            Ok(())
        })
        .on_window_event(|window, event| match event {
            tauri::WindowEvent::CloseRequested { api, .. } => {
                if window.label() == "share-window" {
                    trace_log("share-window CloseRequested -> closing share-window only");
                    let state = window.app_handle().state::<ShareWindowState>();
                    let mut guard = state.0.lock().unwrap_or_else(|e| e.into_inner());
                    *guard = None;
                    return;
                }
                if window.label() == "transfer-window" {
                    trace_log("transfer-window CloseRequested -> closing transfer-window only");
                    let state = window.app_handle().state::<TransferWindowState>();
                    let mut guard = state.0.lock().unwrap_or_else(|e| e.into_inner());
                    *guard = None;
                    return;
                }
                if window.label() == "screen-viewer" || window.label().starts_with("screen-viewer-") {
                    trace_log("screen-viewer CloseRequested -> closing viewer window only");
                    explorer_hook::clear_viewer_capture_for_label(window.label());
                    return;
                }
                if window.label() == "backend-window" {
                    trace_log("backend-window CloseRequested -> hiding (keep-alive)");
                    if let Some(wv) = window.app_handle().get_webview_window("backend-window") {
                        snapshot_backend_window_bounds(&wv, true);
                    }
                    if !ALLOW_EXIT.load(Ordering::SeqCst) {
                        api.prevent_close();
                        let _ = window.hide();
                    }
                    return;
                }
                trace_log("window CloseRequested -> hiding");
                if !ALLOW_EXIT.load(Ordering::SeqCst) {
                    api.prevent_close();
                }
                let wizard_active = window
                    .app_handle()
                    .state::<wizard_state::WizardWindowState>()
                    .is_active();
                if !wizard_state::should_suppress_home_reset(wizard_active) {
                    if let Some(wv) = window.app_handle().get_webview_window(window.label()) {
                        let _ = wv.eval("window.dispatchEvent(new CustomEvent('myserver:reset-home'));");
                    }
                }
                let _ = window.hide();
            }
            tauri::WindowEvent::Destroyed => {
                if window.label() == "screen-viewer" || window.label().starts_with("screen-viewer-") {
                    trace_log(&format!("screen-viewer Destroyed -> clearing hook label={}", window.label()));
                    explorer_hook::clear_viewer_capture_for_label(window.label());
                }
            }
            tauri::WindowEvent::Focused(focused) => {
                if window.label() == "screen-viewer" || window.label().starts_with("screen-viewer-") {
                    explorer_hook::set_viewer_os_focused(window.label(), *focused);
                    let fg_val = explorer_hook::foreground_window_hwnd();
                    let focus_msg = format!(
                        "screen-viewer Focused={} label={} fg={}",
                        focused,
                        window.label(),
                        explorer_hook::describe_hwnd(fg_val)
                    );
                    trace_log(&focus_msg);
                    screen_supervisor::push_external_log(window.app_handle(), "viewer", &focus_msg);
                }
            }
            tauri::WindowEvent::Resized(_) | tauri::WindowEvent::Moved(_) => {
                if window.label() == "backend-window" {
                    if let Some(wv) = window.app_handle().get_webview_window("backend-window") {
                        snapshot_backend_window_bounds(&wv, false);
                    }
                }
            }
            tauri::WindowEvent::DragDrop(drop_event) => {
                if window.label() != "main" {
                    return;
                }
                let wizard_active = window
                    .app_handle()
                    .state::<wizard_state::WizardWindowState>()
                    .is_active();
                if wizard_active {
                    return;
                }
                if let Some(wv) = window.app_handle().get_webview_window("main") {
                    let payload = match drop_event {
                        tauri::DragDropEvent::Enter { paths, .. } => Some(serde_json::json!({
                            "type": "enter",
                            "count": paths.len(),
                        })),
                        tauri::DragDropEvent::Drop { paths, .. } => {
                            let strs: Vec<String> =
                                paths.iter().map(|p| p.to_string_lossy().to_string()).collect();
                            Some(serde_json::json!({
                                "type": "drop",
                                "paths": strs,
                            }))
                        }
                        tauri::DragDropEvent::Leave { .. } => Some(serde_json::json!({
                            "type": "leave",
                        })),
                        _ => None,
                    };
                    if let Some(val) = payload {
                        if let Ok(json_str) = serde_json::to_string(&val) {
                            let _ = wv.eval(&format!(
                                "window.dispatchEvent(new CustomEvent('myserver:drag-drop', {{ detail: {} }}));",
                                json_str
                            ));
                        }
                    }
                }
            }
            _ => {}
        })
        .invoke_handler(tauri::generate_handler![
            log_frontend,
            minimize_window,
            hide_window,
            show_window,
            exit_app,
            start_drag,
            position_above_taskbar,
            set_wizard_mode,
            open_app_window,
            open_in_browser,
            call_core_api,
            open_share_window,
            close_share_window,
            get_share_window_target,
            open_transfer_window,
            close_transfer_window,
            get_transfer_window_state,
            open_backend_window,
            hide_backend_window,
            open_backend_window_with_intent,
            take_backend_open_intent,
            get_backend_bootstrap,
            sync_backend_profiles,
            resolve_active_backend_route,
            set_backend_route_preference,
            update_backend_route_config,
            set_explorer_hotkey_enabled,
            get_desktop_scan_default_dir,
            pick_desktop_folder,
            save_desktop_base64_file,
            open_desktop_folder,
            screen_host_status,
            screen_host_start,
            screen_host_set_always_on,
            screen_host_stop,
            screen_host_generate_pin,
            screen_host_decide_session,
            screen_host_kick_session,
            screen_host_list_trusted_peers,
            screen_host_revoke_trusted_peer,
            open_screen_viewer_window,
            screen_viewer_set_input_capture
        ])
        .build(tauri::generate_context!())
        .expect("error while building tauri application");

    trace_log("builder.build() returned, calling app.run()");
    app.run(|app_handle, event| {
        if let tauri::RunEvent::ExitRequested { api, .. } = event {
            trace_log("RunEvent::ExitRequested");
            if !ALLOW_EXIT.load(Ordering::SeqCst) {
                api.prevent_exit();
            } else {
                screen_supervisor::shutdown_supervisor(app_handle);
                if let Some(wv) = app_handle.get_webview_window("backend-window") {
                    snapshot_backend_window_bounds(&wv, true);
                }
            }
        }
    });
    trace_log("app.run() finished");
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn validate_external_browser_url_accepts_valid_http_and_https() {
        assert_eq!(
            validate_external_browser_url("https://nas.local:8080/share?a=1&b=2").unwrap(),
            "https://nas.local:8080/share?a=1&b=2"
        );
        assert_eq!(
            validate_external_browser_url("  http://192.0.2.10/ui  ").unwrap(),
            "http://192.0.2.10/ui"
        );
        assert_eq!(
            validate_external_browser_url("HTTPS://example.com/Path?x=1#frag").unwrap(),
            "HTTPS://example.com/Path?x=1#frag"
        );
    }

    #[test]
    fn validate_external_browser_url_rejects_dangerous_schemes_and_chars() {
        for bad in [
            "",
            "   ",
            "file:///C:/Windows/calc.exe",
            "javascript:alert(1)",
            "data:text/html,<script>alert(1)</script>",
            "ms-msdt:/id PCWDiagnostic",
            "\\\\server\\share",
            "https://evil.com\" & calc",
            "https://evil.com/'test'",
            "https://evil.com/`id`",
            "https://evil.com/<script>",
            "https://example.com/a\nb",
            "https://example.com/a\0b",
            "https:///path",
            "https://@evil.com/path",
            "https://user@/path",
            "https://.evil.com/path",
            "https://evil.com./path",
            "https://a..b.com/path",
        ] {
            assert!(
                validate_external_browser_url(bad).is_err(),
                "expected Err for {:?}",
                bad
            );
        }
    }

    #[test]
    fn generate_csprng_hex_token_returns_64_hex_chars() {
        let t1 = generate_csprng_hex_token();
        let t2 = generate_csprng_hex_token();
        assert_eq!(t1.len(), 64);
        assert_eq!(t2.len(), 64);
        assert!(t1.chars().all(|c| c.is_ascii_hexdigit() && !c.is_ascii_uppercase()));
        assert!(t2.chars().all(|c| c.is_ascii_hexdigit() && !c.is_ascii_uppercase()));
        assert_ne!(t1, t2);
    }

    #[test]
    fn parse_share_cli_action_parses_share_and_quick_share_forms() {
        let exe = "MyServer-Beta.exe".to_string();
        assert_eq!(
            parse_share_cli_action(&[exe.clone(), "--share".into(), "Z:\\docs\\a.pdf".into()]),
            Some(ShareCliAction::Share("Z:\\docs\\a.pdf".into()))
        );
        assert_eq!(
            parse_share_cli_action(&[exe.clone(), "--share=Z:\\docs\\b.pdf".into()]),
            Some(ShareCliAction::Share("Z:\\docs\\b.pdf".into()))
        );
        assert_eq!(
            parse_share_cli_action(&[exe.clone(), "--quick-share".into(), "Y:\\media".into()]),
            Some(ShareCliAction::QuickShare("Y:\\media".into()))
        );
        assert_eq!(
            parse_share_cli_action(&[exe, "--quick-share=Y:\\media\\clip.mp4".into()]),
            Some(ShareCliAction::QuickShare("Y:\\media\\clip.mp4".into()))
        );
    }

    #[test]
    fn parse_share_cli_action_sanitizes_quotes_spaces_and_drive_root_artifact() {
        let exe = "MyServer-Beta.exe".to_string();
        assert_eq!(
            parse_share_cli_action(&[
                exe.clone(),
                "--share".into(),
                "\"Z:\\Folder With Spaces\\file name.txt\"".into()
            ]),
            Some(ShareCliAction::Share(
                "Z:\\Folder With Spaces\\file name.txt".into()
            ))
        );
        assert_eq!(
            parse_share_cli_action(&[exe.clone(), "--share".into(), "Z:\"".into()]),
            Some(ShareCliAction::Share("Z:\\".into()))
        );
        assert_eq!(
            parse_share_cli_action(&[exe.clone(), "--quick-share=Z:\"".into()]),
            Some(ShareCliAction::QuickShare("Z:\\".into()))
        );
        assert_eq!(
            parse_share_cli_action(&[exe.clone(), "--share".into(), "Z:\\Folder\"".into()]),
            Some(ShareCliAction::Share("Z:\\Folder\\".into()))
        );
        assert_eq!(
            parse_share_cli_action(&[
                exe.clone(),
                "--quick-share".into(),
                "Z:\\Folder With Spaces\"".into()
            ]),
            Some(ShareCliAction::QuickShare("Z:\\Folder With Spaces\\".into()))
        );
        assert_eq!(
            parse_share_cli_action(&[
                exe,
                "--share".into(),
                "\\\\nas-host.local\\Disk1\\Folder\"".into()
            ]),
            Some(ShareCliAction::Share(
                "\\\\nas-host.local\\Disk1\\Folder\\".into()
            ))
        );
    }

    #[test]
    fn parse_share_cli_action_returns_none_for_missing_empty_or_unrelated_args() {
        let exe = "MyServer-Beta.exe".to_string();
        assert_eq!(parse_share_cli_action(&[]), None);
        assert_eq!(parse_share_cli_action(&[exe.clone()]), None);
        assert_eq!(parse_share_cli_action(&[exe.clone(), "--share".into()]), None);
        assert_eq!(
            parse_share_cli_action(&[exe.clone(), "--share".into(), "   ".into()]),
            None
        );
        assert_eq!(parse_share_cli_action(&[exe.clone(), "--share=".into()]), None);
        assert_eq!(
            parse_share_cli_action(&[exe.clone(), "--quick-share".into(), "\"\"".into()]),
            None
        );
        assert_eq!(
            parse_share_cli_action(&[exe, "--minimized".into(), "--foo=bar".into()]),
            None
        );
    }

    #[test]
    fn parse_explorer_cli_action_parses_copy_and_paste_with_quotes_and_spaces() {
        let exe = "MyServer-Beta.exe".to_string();
        assert_eq!(
            parse_explorer_cli_action(&[
                exe.clone(),
                "--explorer-copy".into(),
                "D:\\Folder Uji\\berkas.txt".into()
            ]),
            Some(ExplorerTransferCliAction::Copy(
                "D:\\Folder Uji\\berkas.txt".into()
            ))
        );
        assert_eq!(
            parse_explorer_cli_action(&[
                exe.clone(),
                "--explorer-copy=\"D:\\Folder Uji\\berkas.txt\"".into()
            ]),
            Some(ExplorerTransferCliAction::Copy(
                "D:\\Folder Uji\\berkas.txt".into()
            ))
        );
        assert_eq!(
            parse_explorer_cli_action(&[exe.clone(), "--explorer-paste".into(), "Z:\"".into()]),
            Some(ExplorerTransferCliAction::Paste("Z:\\".into()))
        );
        assert_eq!(
            parse_explorer_cli_action(&[exe.clone(), "--explorer-paste=Z:\"".into()]),
            Some(ExplorerTransferCliAction::Paste("Z:\\".into()))
        );
        assert_eq!(
            parse_explorer_cli_action(&[exe.clone(), "--explorer-copy".into()]),
            None
        );
        assert_eq!(
            parse_explorer_cli_action(&[exe, "--explorer-paste=".into()]),
            None
        );
    }

    #[test]
    fn decode_base64_bytes_handles_valid_whitespace_and_errors() {
        assert_eq!(decode_base64_bytes("").unwrap(), Vec::<u8>::new());
        assert_eq!(decode_base64_bytes("SGVs\r\nbG8=\n").unwrap(), b"Hello".to_vec());
        assert_eq!(decode_base64_bytes("JQ==").unwrap(), b"%".to_vec());
        assert!(decode_base64_bytes("abc").is_err());
        assert!(decode_base64_bytes("ab=c").is_err());
        assert!(decode_base64_bytes("****").is_err());
    }

    #[test]
    fn sanitize_desktop_filename_strips_paths_and_bad_chars() {
        assert_eq!(sanitize_desktop_filename("../../evil:name?.pdf"), "evil_name_.pdf");
        assert_eq!(sanitize_desktop_filename("..."), "Scan.pdf");
        let long_name = format!("{}.pdf", "a".repeat(160));
        let san = sanitize_desktop_filename(&long_name);
        assert!(san.ends_with(".pdf"));
        assert!(san.chars().count() <= 120);
    }

    #[test]
    fn validate_core_api_endpoint_accepts_safe_and_rejects_bad() {
        assert_eq!(validate_core_api_endpoint("backend/profiles").unwrap(), "backend/profiles");
        assert_eq!(validate_core_api_endpoint("/smb/source").unwrap(), "smb/source");
        assert_eq!(validate_core_api_endpoint("wizard_verify-1").unwrap(), "wizard_verify-1");
        for bad in [
            "",
            "/",
            "///",
            "../secret",
            "a/../b",
            "a//b",
            "foo\r\nX-Inject: 1",
            "foo\nbar",
            "foo bar",
            "foo?bar=1",
            "foo\\bar",
            "foo:bar",
        ] {
            assert!(validate_core_api_endpoint(bad).is_err(), "expected Err for {:?}", bad);
        }
    }

    #[test]
    fn format_core_http_error_extracts_message_consistently() {
        assert_eq!(
            format_core_http_error(401, r#"{"error":"Unauthorized"}"#),
            "HTTP 401: Unauthorized"
        );
        assert_eq!(
            format_core_http_error(403, r#"{"detail":"Forbidden"}"#),
            "HTTP 403: Forbidden"
        );
        assert_eq!(
            format_core_http_error(500, "plain error"),
            "HTTP 500: plain error"
        );
    }

    #[test]
    fn scan_extension_and_dir_allowlist_enforce_boundaries() {
        for ok in ["a.pdf", "b.PNG", "c.jpg", "d.jpeg", "e.webp"] {
            assert!(validate_allowed_scan_extension(ok).is_ok(), "expected Ok for {}", ok);
        }
        for bad in ["a.exe", "b.bat", "c.pdf.ps1", "noext", "d.html", "e.js"] {
            assert!(validate_allowed_scan_extension(bad).is_err(), "expected Err for {}", bad);
        }
        let default_dir = std::path::PathBuf::from("/tmp/myserver_scans_default");
        let picked_dir = std::path::PathBuf::from("/tmp/myserver_scans_picked");
        assert!(is_scan_dir_allowed(&default_dir, &default_dir, &[]));
        assert!(is_scan_dir_allowed(&default_dir.join("sub"), &default_dir, &[]));
        assert!(is_scan_dir_allowed(&picked_dir, &default_dir, std::slice::from_ref(&picked_dir)));
        assert!(!is_scan_dir_allowed(
            std::path::Path::new("/tmp/myserver_scans_default_evil"),
            &default_dir,
            &[]
        ));
        assert!(!is_scan_dir_allowed(
            std::path::Path::new("/tmp/other"),
            &default_dir,
            std::slice::from_ref(&picked_dir)
        ));
    }

    #[test]
    fn pick_non_colliding_path_increments_suffix() {
        let base = std::env::temp_dir().join(format!("myserver_scan_test_{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&base);
        std::fs::create_dir_all(&base).unwrap();
        let p1 = pick_non_colliding_path(&base, "doc.pdf");
        assert_eq!(p1.file_name().unwrap().to_str().unwrap(), "doc.pdf");
        std::fs::write(&p1, b"1").unwrap();
        let p2 = pick_non_colliding_path(&base, "doc.pdf");
        assert_eq!(p2.file_name().unwrap().to_str().unwrap(), "doc_2.pdf");
        let _ = std::fs::remove_dir_all(&base);
    }
}
