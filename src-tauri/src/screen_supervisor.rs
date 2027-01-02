//! Supervisor for the `myserver-screen.exe` host sidecar and dedicated WebView2 viewer window.
//!
//! Uses a **Windows Job Object (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`)** so the sidecar process
//! is guaranteed to terminate with 0% orphans on tray exit, crash, or `--elevated-relaunch`.
//! Also exposes Tauri commands for starting/stopping the host, generating pairing/guest PINs,
//! responding to Host Confirm prompts (`Izinkan/Tolak`), kicking sessions, managing trusted
//! devices, and opening the `screen-viewer` window.

use crate::backend_proxy::{emit_backend_event, BackendProxyState};
use crate::screen_host::webrtc_session::{SidecarCommand, SidecarEvent};
use myserver_stream_proto::security::PermissionMode;
use myserver_stream_proto::signaling::MonitorInfo;
use myserver_stream_proto::telemetry::StreamStatsSnapshot;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::VecDeque;
use std::io::{BufRead, BufReader, Write};
use std::path::PathBuf;
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::{Arc, Mutex};
use tauri::{AppHandle, Manager, WebviewUrl, WebviewWindowBuilder};

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PendingConfirmInfo {
    pub session_id: String,
    pub client_device_id: String,
    pub client_name: String,
    pub mode: PermissionMode,
}

const MAX_SIDECAR_LOG_LINES: usize = 120;

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct ScreenHostStatus {
    pub running: bool,
    pub pid: Option<u32>,
    pub device_id: String,
    pub host_pubkey_b64: String,
    pub signaling_connected: bool,
    pub session_state: String,
    pub active_session_id: Option<String>,
    pub active_peer_name: Option<String>,
    pub permission_mode: Option<PermissionMode>,
    pub monitors: Vec<MonitorInfo>,
    pub active_monitor_id: String,
    pub pending_confirm: Option<PendingConfirmInfo>,
    pub latest_stats: Option<StreamStatsSnapshot>,
    pub secure_desktop_warning: Option<String>,
    pub uipi_warning: Option<String>,
    pub last_error: Option<String>,
    pub always_on: bool,
    #[serde(default)]
    pub recent_logs: Vec<String>,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
struct ScreenHostPersistConfig {
    #[serde(default)]
    pub always_on: bool,
}

fn screen_host_config_path() -> Option<PathBuf> {
    #[cfg(target_os = "windows")]
    {
        std::env::var("LOCALAPPDATA")
            .ok()
            .map(|p| PathBuf::from(p).join("MyServer").join("screen_host_config.json"))
    }
    #[cfg(not(target_os = "windows"))]
    {
        if let Ok(local_appdata) = std::env::var("LOCALAPPDATA") {
            return Some(
                PathBuf::from(local_appdata)
                    .join("MyServer")
                    .join("screen_host_config.json"),
            );
        }
        std::env::var("HOME").ok().map(|h| {
            PathBuf::from(h)
                .join(".local")
                .join("share")
                .join("MyServer")
                .join("screen_host_config.json")
        })
    }
}

pub fn is_always_on_enabled() -> bool {
    let Some(path) = screen_host_config_path() else {
        return false;
    };
    let Ok(raw) = std::fs::read_to_string(path) else {
        return false;
    };
    serde_json::from_str::<ScreenHostPersistConfig>(&raw)
        .map(|c| c.always_on)
        .unwrap_or(false)
}

fn save_always_on_enabled(enabled: bool) -> Result<(), String> {
    let Some(path) = screen_host_config_path() else {
        return Err("Unable to resolve screen host config path".to_string());
    };
    if let Some(parent) = path.parent() {
        std::fs::create_dir_all(parent)
            .map_err(|e| format!("Failed to create config dir: {e}"))?;
    }
    let body = serde_json::to_string_pretty(&ScreenHostPersistConfig { always_on: enabled })
        .map_err(|e| format!("Failed to serialize screen host config: {e}"))?;
    std::fs::write(&path, body).map_err(|e| format!("Failed to save screen host config: {e}"))
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct ScreenHostStartOptions {
    pub monitor_id: Option<String>,
    pub target_fps: Option<u32>,
    pub max_bitrate_kbps: Option<u32>,
    pub audio_enabled: Option<bool>,
    pub mute_local_audio: Option<bool>,
    pub backend_base_url: Option<String>,
    pub bearer_token: Option<String>,
    pub device_id: Option<String>,
    pub device_name: Option<String>,
}

#[derive(Debug, Clone, Deserialize)]
pub struct ScreenPinRequest {
    /// `"pair"` for same-account trusted pairing, `"guest"` for cross-account one-time PIN.
    pub kind: String,
    pub mode: Option<String>,
    pub ttl_sec: Option<u32>,
}

#[cfg(target_os = "windows")]
pub(crate) struct WindowsJobGuard(windows::Win32::Foundation::HANDLE);

#[cfg(target_os = "windows")]
unsafe impl Send for WindowsJobGuard {}

#[cfg(target_os = "windows")]
impl WindowsJobGuard {
    pub(crate) fn create_kill_on_close() -> Result<Self, String> {
        use windows::Win32::System::JobObjects::{
            CreateJobObjectW, JobObjectExtendedLimitInformation, SetInformationJobObject,
            JOBOBJECT_EXTENDED_LIMIT_INFORMATION, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
        };
        let handle = unsafe { CreateJobObjectW(None, None) }
            .map_err(|e| format!("CreateJobObjectW failed: {e}"))?;
        let mut info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION::default();
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
        let res = unsafe {
            SetInformationJobObject(
                handle,
                JobObjectExtendedLimitInformation,
                &info as *const _ as *const core::ffi::c_void,
                core::mem::size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
            )
        };
        if let Err(e) = res {
            let _ = unsafe { windows::Win32::Foundation::CloseHandle(handle) };
            return Err(format!("SetInformationJobObject failed: {e}"));
        }
        Ok(Self(handle))
    }

    pub(crate) fn assign_process(&self, child: &Child) -> Result<(), String> {
        use std::os::windows::io::AsRawHandle;
        use windows::Win32::Foundation::HANDLE;
        use windows::Win32::System::JobObjects::AssignProcessToJobObject;
        let proc_handle = HANDLE(child.as_raw_handle() as *mut core::ffi::c_void);
        unsafe { AssignProcessToJobObject(self.0, proc_handle) }
            .map_err(|e| format!("AssignProcessToJobObject failed: {e}"))
    }
}

#[cfg(target_os = "windows")]
impl Drop for WindowsJobGuard {
    fn drop(&mut self) {
        if !self.0.0.is_null() {
            let _ = unsafe { windows::Win32::Foundation::CloseHandle(self.0) };
        }
    }
}

struct SidecarHandle {
    child: Child,
    stdin: Option<ChildStdin>,
    #[cfg(target_os = "windows")]
    _job: Option<WindowsJobGuard>,
}

#[derive(Default)]
struct SupervisorInner {
    process: Option<SidecarHandle>,
    status: ScreenHostStatus,
    recent_logs: VecDeque<String>,
    intentional_stop: bool,
    restart_attempts: u32,
    last_start_opts: ScreenHostStartOptions,
}

fn push_sidecar_log(inner: &Arc<Mutex<SupervisorInner>>, level: &str, message: &str) {
    let ts_sec = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0);
    let clean: String = message.trim().chars().take(240).collect();
    if clean.is_empty() {
        return;
    }
    let line = format!("[{ts_sec}] [{level}] {clean}");
    let mut guard = inner.lock().unwrap_or_else(|e| e.into_inner());
    if guard.recent_logs.len() >= MAX_SIDECAR_LOG_LINES {
        guard.recent_logs.pop_front();
    }
    guard.recent_logs.push_back(line);
    guard.status.recent_logs = guard.recent_logs.iter().cloned().collect();
}

pub fn push_external_log(app: &AppHandle, level: &str, message: &str) {
    if let Some(state) = app.try_state::<ScreenSupervisorState>() {
        push_sidecar_log(&state.inner, level, message);
    }
}

#[derive(Clone, Default)]
pub struct ScreenSupervisorState {
    inner: Arc<Mutex<SupervisorInner>>,
}

pub(crate) fn find_sidecar_executable() -> Result<PathBuf, String> {
    let exe_name = if cfg!(target_os = "windows") {
        "myserver-screen.exe"
    } else {
        "myserver-screen"
    };
    let current = std::env::current_exe().map_err(|e| format!("current_exe failed: {e}"))?;
    let exe_dir = current
        .parent()
        .ok_or_else(|| "Unable to determine executable directory".to_string())?;
    let candidates = [
        exe_dir.join(exe_name),
        exe_dir.join("bin").join(exe_name),
    ];
    for cand in &candidates {
        if cand.is_file() {
            return Ok(cand.clone());
        }
    }
    Err(format!(
        "Sidecar {exe_name} tidak ditemukan di sebelah {}",
        current.display()
    ))
}

fn http_base_to_ws_url(base_url: &str) -> String {
    let trimmed = base_url.trim().trim_end_matches('/');
    let ws_base = if let Some(rest) = trimmed.strip_prefix("https://") {
        format!("wss://{rest}")
    } else if let Some(rest) = trimmed.strip_prefix("http://") {
        format!("ws://{rest}")
    } else if trimmed.starts_with("wss://") || trimmed.starts_with("ws://") {
        trimmed.to_string()
    } else {
        format!("ws://{trimmed}")
    };
    format!("{ws_base}/api/v1/screen-stream/ws")
}

async fn resolve_backend_connection(
    app: &AppHandle,
    override_url: Option<String>,
    override_token: Option<String>,
    override_device_id: Option<String>,
    override_device_name: Option<String>,
) -> Result<(String, String, String, String), String> {
    let proxy = app.state::<BackendProxyState>().inner().clone();
    let _ = proxy.refresh_profiles_from_core().await;
    let snap = proxy.snapshot.read().await.clone();
    let active = if !snap.active_server_id.is_empty() {
        snap.servers.iter().find(|s| s.id == snap.active_server_id)
    } else {
        snap.servers.first()
    };

    let base_url = override_url
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .or_else(|| {
            active.and_then(|s| {
                s.active_base_url
                    .as_deref()
                    .filter(|u| !u.trim().is_empty())
                    .or_else(|| {
                        if !s.primary_base_url.trim().is_empty() {
                            Some(s.primary_base_url.as_str())
                        } else if !s.secondary_base_url.trim().is_empty() {
                            Some(s.secondary_base_url.as_str())
                        } else {
                            None
                        }
                    })
                    .map(|u| u.trim().to_string())
            })
        })
        .ok_or_else(|| "URL MyServer Backend aktif belum tersedia.".to_string())?;

    let token = override_token
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .or_else(|| {
            active
                .and_then(|s| s.auth.as_ref())
                .map(|a| a.access_token.trim().to_string())
                .filter(|t| !t.is_empty())
        })
        .ok_or_else(|| "Token autentikasi Backend tidak tersedia. Silakan login terlebih dahulu.".to_string())?;

    let device_id = override_device_id
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .or_else(|| {
            let trimmed = snap.device_id.trim();
            if trimmed.is_empty() {
                None
            } else {
                Some(trimmed.to_string())
            }
        })
        .unwrap_or_else(|| "desktop-host-default".to_string());

    let device_name = override_device_name
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .or_else(|| {
            let trimmed = snap.device_name.trim();
            if trimmed.is_empty() {
                None
            } else {
                Some(trimmed.to_string())
            }
        })
        .unwrap_or_else(|| "MyServer Desktop".to_string());

    Ok((base_url, token, device_id, device_name))
}

fn build_backend_http_client() -> Result<reqwest::Client, String> {
    reqwest::Client::builder()
        .timeout(std::time::Duration::from_secs(10))
        .danger_accept_invalid_certs(true)
        .build()
        .map_err(|e| format!("Failed to build HTTP client: {e}"))
}

impl ScreenSupervisorState {
    pub fn snapshot(&self) -> ScreenHostStatus {
        let mut guard = self.inner.lock().unwrap_or_else(|e| e.into_inner());
        if let Some(handle) = guard.process.as_mut() {
            if let Ok(Some(_)) = handle.child.try_wait() {
                guard.process = None;
                guard.status.running = false;
                guard.status.pid = None;
                guard.status.signaling_connected = false;
                guard.status.pending_confirm = None;
            }
        }
        guard.status.always_on = is_always_on_enabled();
        guard.status.clone()
    }

    pub fn send_command(&self, cmd: &SidecarCommand) -> Result<(), String> {
        let line = serde_json::to_string(cmd)
            .map_err(|e| format!("Serialize sidecar command failed: {e}"))?;
        let mut guard = self.inner.lock().unwrap_or_else(|e| e.into_inner());
        let Some(handle) = guard.process.as_mut() else {
            return Err("Host sidecar myserver-screen belum berjalan.".to_string());
        };
        let Some(stdin) = handle.stdin.as_mut() else {
            return Err("Stdin pipe ke sidecar tidak tersedia.".to_string());
        };
        writeln!(stdin, "{line}")
            .and_then(|_| stdin.flush())
            .map_err(|e| format!("Gagal mengirim perintah ke sidecar: {e}"))
    }

    pub fn stop_host(&self, app: Option<&AppHandle>, reason: &str) {
        let is_restart = reason == "restart";
        let handle_opt = {
            let mut guard = self.inner.lock().unwrap_or_else(|e| e.into_inner());
            if !is_restart {
                guard.intentional_stop = true;
                guard.restart_attempts = 0;
            }
            let taken = guard.process.take();
            guard.status.running = false;
            guard.status.pid = None;
            guard.status.signaling_connected = false;
            guard.status.session_state = "idle".to_string();
            guard.status.active_session_id = None;
            guard.status.active_peer_name = None;
            guard.status.pending_confirm = None;
            guard.status.secure_desktop_warning = None;
            guard.status.uipi_warning = None;
            if !reason.trim().is_empty() {
                guard.status.last_error = None;
            }
            taken
        };
        if !is_restart {
            push_sidecar_log(&self.inner, "INFO", &format!("stop_host ({reason})"));
        }

        if let Some(mut handle) = handle_opt {
            if let Some(mut stdin) = handle.stdin.take() {
                let _ = writeln!(stdin, r#"{{"cmd":"shutdown"}}"#);
                let _ = stdin.flush();
            }
            let deadline = std::time::Instant::now() + std::time::Duration::from_millis(600);
            while std::time::Instant::now() < deadline {
                if matches!(handle.child.try_wait(), Ok(Some(_))) {
                    break;
                }
                std::thread::sleep(std::time::Duration::from_millis(40));
            }
            let _ = handle.child.kill();
            let _ = handle.child.wait();
            // `_job` drops here and terminates any descendants via JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE.
        }

        if let Some(app_handle) = app {
            emit_backend_event(
                app_handle,
                "myserver:screen-host-event",
                &json!({
                    "event": "stopped",
                    "reason": reason,
                }),
            );
        }
    }

    pub fn start_host_with_config(
        &self,
        app: &AppHandle,
        http_base_url: String,
        bearer_token: String,
        device_id: String,
        device_name: String,
        opts: ScreenHostStartOptions,
    ) -> Result<ScreenHostStatus, String> {
        self.stop_host(None, "restart");

        let sidecar_exe = find_sidecar_executable()?;
        let ws_url = http_base_to_ws_url(&http_base_url);
        let parent_pid = std::process::id();

        let mut cmd = Command::new(&sidecar_exe);
        cmd.arg("--parent-pid")
            .arg(parent_pid.to_string())
            .arg("--signaling-url")
            .arg(&ws_url)
            .arg("--http-base-url")
            .arg(&http_base_url)
            .arg("--device-id")
            .arg(&device_id)
            .arg("--device-name")
            .arg(&device_name)
            .arg("--target-fps")
            .arg(opts.target_fps.unwrap_or(60).clamp(15, 120).to_string())
            .arg("--max-bitrate-kbps")
            .arg(opts.max_bitrate_kbps.unwrap_or(18_000).clamp(800, 35_000).to_string())
            .arg("--audio-enabled")
            .arg(if opts.audio_enabled.unwrap_or(true) { "true" } else { "false" })
            .arg("--mute-local-audio")
            .arg(if opts.mute_local_audio.unwrap_or(false) { "true" } else { "false" })
            .env("MYSERVER_SCREEN_TOKEN", &bearer_token)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());

        if let Some(mon_id) = opts.monitor_id.as_deref().map(str::trim).filter(|s| !s.is_empty()) {
            cmd.arg("--monitor-id").arg(mon_id);
        }

        #[cfg(target_os = "windows")]
        {
            use std::os::windows::process::CommandExt;
            const CREATE_NO_WINDOW: u32 = 0x0800_0000;
            cmd.creation_flags(CREATE_NO_WINDOW);
        }

        let mut child = cmd
            .spawn()
            .map_err(|e| format!("Gagal menjalankan {}: {e}", sidecar_exe.display()))?;
        let pid = child.id();

        #[cfg(target_os = "windows")]
        let job_guard = match WindowsJobGuard::create_kill_on_close() {
            Ok(job) => {
                if let Err(err) = job.assign_process(&child) {
                    crate::trace_log(&format!("screen_supervisor: {err}"));
                }
                Some(job)
            }
            Err(err) => {
                crate::trace_log(&format!("screen_supervisor: {err}"));
                None
            }
        };

        let stdin = child.stdin.take();
        let stdout = child.stdout.take();
        let stderr = child.stderr.take();

        let status_snapshot = {
            let mut guard = self.inner.lock().unwrap_or_else(|e| e.into_inner());
            let mut saved_opts = opts.clone();
            // Never cache bearer tokens across restarts; resolve fresh tokens from BackendProxyState.
            saved_opts.bearer_token = None;
            guard.last_start_opts = saved_opts;
            guard.intentional_stop = false;
            let preserved_logs = guard.recent_logs.iter().cloned().collect();
            guard.status = ScreenHostStatus {
                running: true,
                pid: Some(pid),
                device_id: device_id.clone(),
                session_state: "starting".to_string(),
                always_on: is_always_on_enabled(),
                recent_logs: preserved_logs,
                ..ScreenHostStatus::default()
            };
            guard.process = Some(SidecarHandle {
                child,
                stdin,
                #[cfg(target_os = "windows")]
                _job: job_guard,
            });
            guard.status.always_on = is_always_on_enabled();
            guard.status.clone()
        };
        push_sidecar_log(&self.inner, "INFO", &format!("started myserver-screen PID {pid}"));

        if let Some(out) = stdout {
            let inner_ref = self.inner.clone();
            let app_clone = app.clone();
            std::thread::Builder::new()
                .name("myserver-screen-stdout-reader".to_string())
                .spawn(move || {
                    let reader = BufReader::new(out);
                    for line_res in reader.lines() {
                        let Ok(line) = line_res else {
                            break;
                        };
                        let trimmed = line.trim();
                        if trimmed.is_empty() {
                            continue;
                        }
                        if let Ok(ev) = serde_json::from_str::<SidecarEvent>(trimmed) {
                            match &ev {
                                SidecarEvent::Error { message } => {
                                    push_sidecar_log(&inner_ref, "ERROR", message);
                                }
                                SidecarEvent::SignalingState { connected, detail } => {
                                    push_sidecar_log(
                                        &inner_ref,
                                        "SIG",
                                        &format!("connected={connected} detail={detail}"),
                                    );
                                }
                                SidecarEvent::SessionState { state, reason, .. } => {
                                    push_sidecar_log(
                                        &inner_ref,
                                        "SESS",
                                        &format!(
                                            "state={state} reason={}",
                                            reason.as_deref().unwrap_or("-")
                                        ),
                                    );
                                }
                                SidecarEvent::SecureDesktopWarning { active, reason } => {
                                    push_sidecar_log(
                                        &inner_ref,
                                        "WARN",
                                        &format!("secure_desktop={active} {reason}"),
                                    );
                                }
                                SidecarEvent::UipiWarning { active, message } => {
                                    push_sidecar_log(
                                        &inner_ref,
                                        "WARN",
                                        &format!("uipi={active} {message}"),
                                    );
                                }
                                _ => {}
                            }
                            apply_sidecar_event(&inner_ref, &ev);
                            if let Ok(val) = serde_json::to_value(&ev) {
                                emit_backend_event(&app_clone, "myserver:screen-host-event", &val);
                            }
                        } else {
                            push_sidecar_log(&inner_ref, "STDOUT", trimmed);
                        }
                    }
                    let schedule_restart = {
                        let mut guard = inner_ref.lock().unwrap_or_else(|e| e.into_inner());
                        let was_same_pid = guard.status.pid == Some(pid);
                        if was_same_pid {
                            guard.process = None;
                            guard.status.running = false;
                            guard.status.pid = None;
                            guard.status.signaling_connected = false;
                            guard.status.pending_confirm = None;
                        }
                        if was_same_pid
                            && !guard.intentional_stop
                            && guard.status.session_state != "revoked"
                            && is_always_on_enabled()
                            && guard.restart_attempts < 6
                        {
                            let steps_secs = [2u64, 4, 8, 15, 30, 30];
                            let idx = (guard.restart_attempts as usize).min(steps_secs.len() - 1);
                            guard.restart_attempts = guard.restart_attempts.saturating_add(1);
                            Some((
                                steps_secs[idx],
                                guard.restart_attempts,
                                guard.last_start_opts.clone(),
                            ))
                        } else {
                            None
                        }
                    };
                    if let Some((delay_secs, attempt, retry_opts)) = schedule_restart {
                        push_sidecar_log(
                            &inner_ref,
                            "WARN",
                            &format!(
                                "myserver-screen PID {pid} exited unexpectedly; auto-restarting in {delay_secs}s (attempt {attempt}/6)"
                            ),
                        );
                        let inner_restart = inner_ref.clone();
                        let app_restart = app_clone.clone();
                        tauri::async_runtime::spawn(async move {
                            tokio::time::sleep(std::time::Duration::from_secs(delay_secs)).await;
                            let should_proceed = {
                                let guard = inner_restart.lock().unwrap_or_else(|e| e.into_inner());
                                !guard.intentional_stop
                                    && !guard.status.running
                                    && is_always_on_enabled()
                            };
                            if !should_proceed {
                                return;
                            }
                            let Some(sup) = app_restart.try_state::<ScreenSupervisorState>() else {
                                return;
                            };
                            match resolve_backend_connection(
                                &app_restart,
                                retry_opts.backend_base_url.clone(),
                                None,
                                retry_opts.device_id.clone(),
                                retry_opts.device_name.clone(),
                            )
                            .await
                            {
                                Ok((base_url, token, dev_id, dev_name)) => {
                                    if let Err(err) = sup.start_host_with_config(
                                        &app_restart,
                                        base_url,
                                        token,
                                        dev_id,
                                        dev_name,
                                        retry_opts,
                                    ) {
                                        push_sidecar_log(
                                            &inner_restart,
                                            "ERROR",
                                            &format!("auto-restart failed: {err}"),
                                        );
                                    }
                                }
                                Err(err) => {
                                    push_sidecar_log(
                                        &inner_restart,
                                        "ERROR",
                                        &format!("auto-restart token refresh failed: {err}"),
                                    );
                                }
                            }
                        });
                    }
                })
                .ok();
        }

        if let Some(err_stream) = stderr {
            let inner_ref = self.inner.clone();
            let app_clone = app.clone();
            std::thread::Builder::new()
                .name("myserver-screen-stderr-reader".to_string())
                .spawn(move || {
                    let reader = BufReader::new(err_stream);
                    for line_res in reader.lines() {
                        let Ok(line) = line_res else {
                            break;
                        };
                        let trimmed = line.trim();
                        if trimmed.is_empty() {
                            continue;
                        }
                        crate::trace_log(&format!("myserver-screen stderr: {trimmed}"));
                        push_sidecar_log(&inner_ref, "STDERR", trimmed);
                        let msg = trimmed.chars().take(240).collect::<String>();
                        let ev = SidecarEvent::Error {
                            message: msg.clone(),
                        };
                        apply_sidecar_event(&inner_ref, &ev);
                        if let Ok(val) = serde_json::to_value(&ev) {
                            emit_backend_event(&app_clone, "myserver:screen-host-event", &val);
                        }
                    }
                })
                .ok();
        }

        crate::trace_log(&format!("screen_supervisor: started myserver-screen PID {pid}"));
        Ok(status_snapshot)
    }
}

fn apply_sidecar_event(inner: &Arc<Mutex<SupervisorInner>>, ev: &SidecarEvent) {
    let mut guard = inner.lock().unwrap_or_else(|e| e.into_inner());
    match ev {
        SidecarEvent::Ready {
            pid,
            device_id,
            host_pubkey_b64,
        } => {
            guard.status.running = true;
            guard.status.pid = Some(*pid);
            guard.status.device_id = device_id.clone();
            guard.status.host_pubkey_b64 = host_pubkey_b64.clone();
        }
        SidecarEvent::SignalingState { connected, detail } => {
            guard.status.signaling_connected = *connected;
            if *connected {
                guard.restart_attempts = 0;
            }
            if !connected && detail == "stopped" {
                guard.status.session_state = "idle".to_string();
            }
        }
        SidecarEvent::Monitors {
            monitors,
            active_monitor_id,
        } => {
            guard.status.monitors = monitors.clone();
            guard.status.active_monitor_id = active_monitor_id.clone();
        }
        SidecarEvent::HostConfirmRequest {
            session_id,
            client_device_id,
            client_name,
            mode,
        } => {
            guard.status.pending_confirm = Some(PendingConfirmInfo {
                session_id: session_id.clone(),
                client_device_id: client_device_id.clone(),
                client_name: client_name.clone(),
                mode: *mode,
            });
        }
        SidecarEvent::SessionState {
            session_id,
            state,
            peer_name,
            mode,
            reason,
        } => {
            guard.status.session_state = state.clone();
            guard.status.active_session_id = session_id.clone();
            guard.status.active_peer_name = peer_name.clone();
            guard.status.permission_mode = *mode;
            if matches!(state.as_str(), "idle" | "revoked") {
                guard.status.pending_confirm = None;
                guard.status.latest_stats = None;
            }
            if state == "negotiating" || state == "streaming" {
                guard.status.pending_confirm = None;
            }
            if let Some(r) = reason {
                if state == "revoked" {
                    guard.status.last_error = Some(r.clone());
                }
            }
        }
        SidecarEvent::Stats { snapshot, .. } => {
            guard.status.latest_stats = Some(snapshot.clone());
        }
        SidecarEvent::SecureDesktopWarning { active, reason } => {
            guard.status.secure_desktop_warning = if *active { Some(reason.clone()) } else { None };
        }
        SidecarEvent::UipiWarning { active, message } => {
            guard.status.uipi_warning = if *active { Some(message.clone()) } else { None };
        }
        SidecarEvent::Error { message } => {
            guard.status.last_error = Some(message.clone());
        }
    }
}

/// Immediately terminates the host sidecar when the user logs out or switches accounts/servers.
pub fn on_account_context_changed(app: &AppHandle, reason: &str) {
    if let Some(state) = app.try_state::<ScreenSupervisorState>() {
        if state.snapshot().running {
            crate::trace_log(&format!(
                "screen_supervisor: stopping sidecar due to context change ({reason})"
            ));
            state.stop_host(Some(app), reason);
        }
    }
}

/// Terminates the host sidecar cleanly on tray quit or application shutdown.
pub fn shutdown_supervisor(app: &AppHandle) {
    if let Some(state) = app.try_state::<ScreenSupervisorState>() {
        state.stop_host(None, "app_exit");
    }
}

fn sanitize_viewer_window_label(params: Option<&Value>) -> String {
    let raw = params
        .and_then(|p| p.get("window_label").and_then(|v| v.as_str()))
        .unwrap_or("");
    let cleaned: String = raw
        .trim()
        .chars()
        .filter(|c| c.is_ascii_alphanumeric() || *c == '-' || *c == '_')
        .take(48)
        .collect();
    if cleaned == "screen-viewer" || cleaned.starts_with("screen-viewer-") {
        return cleaned;
    }
    let is_virtual = params
        .and_then(|p| p.get("display_mode").and_then(|v| v.as_str()))
        .map(|m| m.eq_ignore_ascii_case("virtual"))
        .unwrap_or(false);
    if is_virtual {
        let raw_key = params
            .and_then(|p| {
                p.get("app_package")
                    .or_else(|| p.get("stream_id"))
                    .and_then(|v| v.as_str())
            })
            .unwrap_or("app");
        let slug: String = raw_key
            .chars()
            .filter(|c| c.is_ascii_alphanumeric() || *c == '-' || *c == '_')
            .take(30)
            .collect();
        return format!("screen-viewer-app-{}", if slug.is_empty() { "app" } else { &slug });
    }
    "screen-viewer".to_string()
}

pub async fn open_or_focus_screen_viewer_window(
    app: &AppHandle,
    params: Option<Value>,
) -> Result<(), String> {
    let proxy = app.state::<BackendProxyState>().inner().clone();
    let api_base = proxy.proxy_base_url();
    let (ws_base, token, device_id, device_name) =
        resolve_backend_connection(app, None, None, None, None).await?;

    let window_label = sanitize_viewer_window_label(params.as_ref());
    let viewer_device_id = if window_label == "screen-viewer" {
        format!("{device_id}_screen-viewer")
    } else {
        let suffix = format!("_{window_label}");
        let max_base = 80usize.saturating_sub(suffix.len());
        let base: String = device_id.chars().take(max_base).collect();
        format!("{base}{suffix}")
    };

    let is_android_host = params
        .as_ref()
        .map(|p| {
            let tk = p.get("target_kind").and_then(|v| v.as_str()).unwrap_or("");
            let plat = p.get("platform").and_then(|v| v.as_str()).unwrap_or("");
            tk.eq_ignore_ascii_case("android_host") || plat.eq_ignore_ascii_case("android")
        })
        .unwrap_or(false);

    let (init_w, init_h, min_w, min_h) = if is_android_host {
        (420.0, 860.0, 280.0, 480.0)
    } else {
        (1280.0, 760.0, 640.0, 420.0)
    };

    let title = params
        .as_ref()
        .and_then(|p| p.get("device_name").and_then(|v| v.as_str()))
        .map(|s| s.trim())
        .filter(|s| !s.is_empty())
        .map(|name| {
            if is_android_host {
                format!("{name} — Remote Phone")
            } else {
                format!("{name} — Remote PC")
            }
        })
        .unwrap_or_else(|| "My-Server Screen Viewer".to_string());

    let bootstrap_val = json!({
        "apiBase": api_base,
        "wsBase": ws_base,
        "token": token,
        "deviceId": viewer_device_id,
        "deviceName": device_name,
        "windowLabel": window_label,
    });
    let bootstrap_json = serde_json::to_string(&bootstrap_val)
        .map_err(|e| format!("Gagal menyerialisasi bootstrap viewer: {e}"))?;
    let params_json = params
        .as_ref()
        .and_then(|p| serde_json::to_string(p).ok())
        .unwrap_or_else(|| "{}".to_string());

    if let Some(wv) = app.get_webview_window(&window_label) {
        crate::explorer_hook::clear_viewer_capture_for_label(&window_label);
        let _ = wv.set_title(&title);
        if !wv.is_fullscreen().unwrap_or(false) {
            let _ = wv.set_min_size(Some(tauri::LogicalSize::new(min_w, min_h)));
            let _ = wv.set_size(tauri::LogicalSize::new(init_w, init_h));
        }
        let eval_js = format!(
            "window.__MYSERVER_DESKTOP_SHELL__ = true; \
             window.__MYSERVER_SCREEN_VIEWER_BOOTSTRAP__ = {bootstrap_json}; \
             window.__MYSERVER_SCREEN_VIEWER_PARAMS__ = {params_json}; \
             window.dispatchEvent(new CustomEvent('myserver:screen-viewer-open', {{ detail: {params_json} }}));"
        );
        let _ = wv.eval(&eval_js);
        let _ = wv.unminimize();
        let _ = wv.show();
        let _ = wv.set_focus();
        return Ok(());
    }

    let init_js = format!(
        "window.__MYSERVER_DESKTOP_SHELL__ = true; \
         window.__MYSERVER_SCREEN_VIEWER_BOOTSTRAP__ = {bootstrap_json}; \
         window.__MYSERVER_SCREEN_VIEWER_PARAMS__ = {params_json};"
    );

    let url_path = format!("backend/screen-viewer.html?window=screen-viewer&label={window_label}");
    let win = WebviewWindowBuilder::new(
        app,
        &window_label,
        WebviewUrl::App(url_path.into()),
    )
    .title(&title)
    .inner_size(init_w, init_h)
    .min_inner_size(min_w, min_h)
    .background_color(tauri::webview::Color(0x0D, 0x0F, 0x10, 0xFF))
    .resizable(true)
    .decorations(true)
    .transparent(false)
    .always_on_top(false)
    .center()
    .initialization_script(&init_js)
    .build()
    .map_err(|e| format!("Gagal membuka screen-viewer window: {e}"))?;

    crate::set_window_taskbar_icon(&win);
    let _ = win.show();
    let _ = win.set_focus();
    Ok(())
}

pub fn screen_host_status(
    state: tauri::State<'_, ScreenSupervisorState>,
) -> ScreenHostStatus {
    state.snapshot()
}

pub async fn screen_host_start(
    app: AppHandle,
    state: tauri::State<'_, ScreenSupervisorState>,
    options: Option<ScreenHostStartOptions>,
) -> Result<ScreenHostStatus, String> {
    let opts = options.unwrap_or_default();
    let (base_url, token, device_id, device_name) = resolve_backend_connection(
        &app,
        opts.backend_base_url.clone(),
        opts.bearer_token.clone(),
        opts.device_id.clone(),
        opts.device_name.clone(),
    )
    .await?;
    state.start_host_with_config(&app, base_url, token, device_id, device_name, opts)
}

pub async fn screen_host_set_always_on(
    app: AppHandle,
    state: tauri::State<'_, ScreenSupervisorState>,
    enabled: bool,
    options: Option<ScreenHostStartOptions>,
) -> Result<ScreenHostStatus, String> {
    save_always_on_enabled(enabled)?;
    if enabled && !state.snapshot().running {
        let opts = options.unwrap_or_default();
        match resolve_backend_connection(
            &app,
            opts.backend_base_url.clone(),
            opts.bearer_token.clone(),
            opts.device_id.clone(),
            opts.device_name.clone(),
        )
        .await
        {
            Ok((base_url, token, device_id, device_name)) => {
                if let Err(err) = state.start_host_with_config(&app, base_url, token, device_id, device_name, opts) {
                    let mut guard = state.inner.lock().unwrap_or_else(|e| e.into_inner());
                    guard.status.last_error = Some(err);
                }
            }
            Err(err) => {
                let mut guard = state.inner.lock().unwrap_or_else(|e| e.into_inner());
                guard.status.last_error = Some(err);
            }
        }
    }
    Ok(state.snapshot())
}

pub async fn try_autostart_host(app: &AppHandle) {
    if !is_always_on_enabled() {
        return;
    }
    let Some(state) = app.try_state::<ScreenSupervisorState>() else {
        return;
    };
    if state.snapshot().running {
        return;
    }
    for attempt in 0..3 {
        if !is_always_on_enabled() || state.snapshot().running {
            return;
        }
        if let Ok((base_url, token, device_id, device_name)) =
            resolve_backend_connection(app, None, None, None, None).await
        {
            let res = state.start_host_with_config(
                app,
                base_url,
                token,
                device_id,
                device_name,
                ScreenHostStartOptions::default(),
            );
            if res.is_ok() {
                crate::trace_log("screen_supervisor: Always On host auto-started silently");
                return;
            }
        }
        if attempt < 2 {
            tokio::time::sleep(std::time::Duration::from_secs(5)).await;
        }
    }
}

pub fn screen_host_stop(
    app: AppHandle,
    state: tauri::State<'_, ScreenSupervisorState>,
) -> Result<ScreenHostStatus, String> {
    state.stop_host(Some(&app), "user_stopped");
    Ok(state.snapshot())
}

pub async fn screen_host_generate_pin(
    app: AppHandle,
    state: tauri::State<'_, ScreenSupervisorState>,
    request: ScreenPinRequest,
) -> Result<Value, String> {
    let (base_url, token, device_id, _name) =
        resolve_backend_connection(&app, None, None, None, None).await?;
    let snap = state.snapshot();
    let host_device_id = if !snap.device_id.trim().is_empty() {
        snap.device_id
    } else {
        device_id
    };

    let (path, body) = if request.kind.eq_ignore_ascii_case("pair") {
        (
            "pair-pin",
            json!({
                "host_device_id": host_device_id,
                "host_pubkey_b64": snap.host_pubkey_b64,
                "ttl_sec": request.ttl_sec.unwrap_or(180).clamp(30, 180),
            }),
        )
    } else {
        (
            "guest-pin",
            json!({
                "host_device_id": host_device_id,
                "mode": request.mode.unwrap_or_else(|| "view_only".to_string()),
                "ttl_sec": request.ttl_sec.unwrap_or(180).clamp(30, 180),
            }),
        )
    };

    let url = format!("{}/api/v1/screen-stream/{path}", base_url.trim_end_matches('/'));
    let client = build_backend_http_client()?;
    let resp = client
        .post(&url)
        .bearer_auth(&token)
        .json(&body)
        .send()
        .await
        .map_err(|e| format!("Gagal menghubungi backend PIN endpoint: {e}"))?;
    let status = resp.status();
    let val: Value = resp
        .json()
        .await
        .unwrap_or_else(|_| json!({ "detail": "Invalid JSON response" }));
    if !status.is_success() {
        let msg = val
            .get("detail")
            .and_then(|v| v.as_str())
            .unwrap_or("PIN generation failed");
        return Err(format!("HTTP {}: {msg}", status.as_u16()));
    }
    Ok(val)
}

pub fn screen_host_decide_session(
    state: tauri::State<'_, ScreenSupervisorState>,
    session_id: String,
    accepted: bool,
    granted_mode: Option<String>,
    reason: Option<String>,
) -> Result<(), String> {
    let mode = granted_mode.as_deref().map(|m| {
        if m.eq_ignore_ascii_case("control") {
            PermissionMode::Control
        } else {
            PermissionMode::ViewOnly
        }
    });
    state.send_command(&SidecarCommand::HostDecision {
        session_id,
        accepted,
        granted_mode: mode,
        reason,
    })
}

pub fn screen_host_kick_session(
    state: tauri::State<'_, ScreenSupervisorState>,
    session_id: Option<String>,
    reason: Option<String>,
) -> Result<(), String> {
    let sid = session_id
        .or_else(|| state.snapshot().active_session_id)
        .ok_or_else(|| "Tidak ada sesi Screen Stream aktif.".to_string())?;
    state.send_command(&SidecarCommand::KickSession {
        session_id: sid,
        reason,
    })
}

pub async fn screen_host_list_trusted_peers(app: AppHandle) -> Result<Value, String> {
    let (base_url, token, _device_id, _name) =
        resolve_backend_connection(&app, None, None, None, None).await?;
    let url = format!(
        "{}/api/v1/screen-stream/trusted-peers",
        base_url.trim_end_matches('/')
    );
    let client = build_backend_http_client()?;
    let resp = client
        .get(&url)
        .bearer_auth(&token)
        .send()
        .await
        .map_err(|e| format!("Gagal mengambil daftar trusted peers: {e}"))?;
    let status = resp.status();
    let val: Value = resp
        .json()
        .await
        .unwrap_or_else(|_| json!({ "detail": "Invalid JSON response" }));
    if !status.is_success() {
        let msg = val
            .get("detail")
            .and_then(|v| v.as_str())
            .unwrap_or("Request failed");
        return Err(format!("HTTP {}: {msg}", status.as_u16()));
    }
    Ok(val)
}

pub async fn screen_host_revoke_trusted_peer(
    app: AppHandle,
    state: tauri::State<'_, ScreenSupervisorState>,
    peer_id: i64,
) -> Result<Value, String> {
    let (base_url, token, _device_id, _name) =
        resolve_backend_connection(&app, None, None, None, None).await?;
    let url = format!(
        "{}/api/v1/screen-stream/trusted-peers/{peer_id}",
        base_url.trim_end_matches('/')
    );
    let client = build_backend_http_client()?;
    let resp = client
        .delete(&url)
        .bearer_auth(&token)
        .send()
        .await
        .map_err(|e| format!("Gagal mencabut trusted peer: {e}"))?;
    let status = resp.status();
    let val: Value = resp
        .json()
        .await
        .unwrap_or_else(|_| json!({ "detail": "Invalid JSON response" }));
    if !status.is_success() {
        let msg = val
            .get("detail")
            .and_then(|v| v.as_str())
            .unwrap_or("Revoke failed");
        return Err(format!("HTTP {}: {msg}", status.as_u16()));
    }
    // Backend `_kick_sessions_for_pair` emits targeted `session_kick` only for the revoked peer.
    let _ = state;
    Ok(val)
}

pub async fn open_screen_viewer_window(
    app: AppHandle,
    params: Option<Value>,
) -> Result<(), String> {
    open_or_focus_screen_viewer_window(&app, params).await
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn http_base_to_ws_url_converts_http_and_https() {
        assert_eq!(
            http_base_to_ws_url("https://example.com/"),
            "wss://example.com/api/v1/screen-stream/ws"
        );
        assert_eq!(
            http_base_to_ws_url("http://192.168.50.10:8080"),
            "ws://192.168.50.10:8080/api/v1/screen-stream/ws"
        );
    }

    #[test]
    fn apply_sidecar_event_updates_pending_confirm_and_clears_on_idle() {
        let inner = Arc::new(Mutex::new(SupervisorInner::default()));
        apply_sidecar_event(
            &inner,
            &SidecarEvent::HostConfirmRequest {
                session_id: "s-1".into(),
                client_device_id: "and-1".into(),
                client_name: "Pixel".into(),
                mode: PermissionMode::Control,
            },
        );
        assert!(inner.lock().unwrap().status.pending_confirm.is_some());

        apply_sidecar_event(
            &inner,
            &SidecarEvent::SessionState {
                session_id: None,
                state: "idle".into(),
                peer_name: None,
                mode: None,
                reason: None,
            },
        );
        assert!(inner.lock().unwrap().status.pending_confirm.is_none());
    }

    #[test]
    fn push_sidecar_log_caps_at_max_lines() {
        let inner = Arc::new(Mutex::new(SupervisorInner::default()));
        for i in 0..(MAX_SIDECAR_LOG_LINES + 25) {
            push_sidecar_log(&inner, "INFO", &format!("line {i}"));
        }
        let guard = inner.lock().unwrap();
        assert_eq!(guard.recent_logs.len(), MAX_SIDECAR_LOG_LINES);
        assert_eq!(guard.status.recent_logs.len(), MAX_SIDECAR_LOG_LINES);
        assert!(guard.status.recent_logs.last().unwrap().contains(&format!("line {}", MAX_SIDECAR_LOG_LINES + 24)));
    }
}
