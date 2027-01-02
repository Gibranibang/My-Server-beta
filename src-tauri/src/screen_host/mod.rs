//! My-Server Windows Screen Stream host sidecar (`myserver-screen.exe`).
//!
//! 100% Rust media engine (DXGI/WGC -> Media Foundation HW H.264 -> `str0m` WebRTC,
//! WASAPI Loopback -> Opus, Win32 `SendInput` with 300ms dead-man switch).
//! Supervised via Windows Job Object (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`) and
//! a secondary parent PID watchdog thread.

pub mod audio_wasapi;
pub mod capture_dxgi;
pub mod encode_mft;
pub mod input_win32;
pub mod webrtc_session;

use tokio::io::{AsyncBufReadExt, BufReader};
use tokio::sync::mpsc;
use webrtc_session::{emit_sidecar_event, run_webrtc_host_loop, SidecarCommand, SidecarEvent, WebRtcSessionConfig};

#[derive(Debug, Clone)]
pub struct SidecarCliArgs {
    pub parent_pid: Option<u32>,
    pub signaling_url: String,
    pub http_base_url: String,
    pub bearer_token: String,
    pub device_id: String,
    pub device_name: String,
    pub monitor_id: Option<String>,
    pub target_fps: u32,
    pub max_bitrate_kbps: u32,
    pub audio_enabled: bool,
    pub mute_local_audio: bool,
}

impl SidecarCliArgs {
    pub fn parse_from<I, S>(iter: I) -> Result<Self, String>
    where
        I: IntoIterator<Item = S>,
        S: Into<String>,
    {
        let args: Vec<String> = iter.into_iter().map(Into::into).collect();
        let mut parent_pid: Option<u32> = None;
        let mut signaling_url = String::new();
        let mut http_base_url = String::new();
        let mut bearer_token = std::env::var("MYSERVER_SCREEN_TOKEN").unwrap_or_default();
        let mut device_id = String::new();
        let mut device_name = "MyServer PC".to_string();
        let mut monitor_id: Option<String> = None;
        let mut target_fps: u32 = 60;
        let mut max_bitrate_kbps: u32 = 18_000;
        let mut audio_enabled = true;
        let mut mute_local_audio = false;

        let mut i = 0usize;
        while i < args.len() {
            let arg = args[i].as_str();
            let mut next_val = || -> Option<String> {
                i += 1;
                args.get(i).cloned()
            };
            match arg {
                "--parent-pid" => {
                    if let Some(v) = next_val() {
                        parent_pid = v.trim().parse::<u32>().ok();
                    }
                }
                "--signaling-url" => {
                    if let Some(v) = next_val() {
                        signaling_url = v;
                    }
                }
                "--http-base-url" => {
                    if let Some(v) = next_val() {
                        http_base_url = v;
                    }
                }
                "--token" => {
                    if let Some(v) = next_val() {
                        bearer_token = v;
                    }
                }
                "--device-id" => {
                    if let Some(v) = next_val() {
                        device_id = v;
                    }
                }
                "--device-name" => {
                    if let Some(v) = next_val() {
                        device_name = v;
                    }
                }
                "--monitor-id" => {
                    if let Some(v) = next_val() {
                        let trimmed = v.trim().to_string();
                        monitor_id = if trimmed.is_empty() { None } else { Some(trimmed) };
                    }
                }
                "--target-fps" => {
                    if let Some(v) = next_val() {
                        if let Ok(fps) = v.trim().parse::<u32>() {
                            target_fps = fps.clamp(15, 120);
                        }
                    }
                }
                "--max-bitrate-kbps" => {
                    if let Some(v) = next_val() {
                        if let Ok(kbps) = v.trim().parse::<u32>() {
                            max_bitrate_kbps = kbps.clamp(800, 35_000);
                        }
                    }
                }
                "--audio-enabled" => {
                    if let Some(v) = next_val() {
                        audio_enabled = matches!(v.trim().to_ascii_lowercase().as_str(), "1" | "true" | "yes");
                    }
                }
                "--mute-local-audio" => {
                    if let Some(v) = next_val() {
                        mute_local_audio = matches!(v.trim().to_ascii_lowercase().as_str(), "1" | "true" | "yes");
                    }
                }
                _ => {}
            }
            i += 1;
        }

        if signaling_url.trim().is_empty() {
            return Err("Missing --signaling-url argument".to_string());
        }
        if http_base_url.trim().is_empty() {
            return Err("Missing --http-base-url argument".to_string());
        }
        if device_id.trim().is_empty() {
            return Err("Missing --device-id argument".to_string());
        }

        Ok(Self {
            parent_pid,
            signaling_url,
            http_base_url,
            bearer_token,
            device_id,
            device_name,
            monitor_id,
            target_fps,
            max_bitrate_kbps,
            audio_enabled,
            mute_local_audio,
        })
    }
}

#[cfg(target_os = "windows")]
fn spawn_parent_watchdog(parent_pid: u32, cmd_tx: mpsc::Sender<SidecarCommand>) {
    use windows::Win32::Foundation::CloseHandle;
    use windows::Win32::System::Threading::{
        OpenProcess, WaitForSingleObject, INFINITE, PROCESS_SYNCHRONIZE,
    };

    let _ = std::thread::Builder::new()
        .name("myserver-screen-parent-watchdog".to_string())
        .spawn(move || {
            let Ok(handle) = (unsafe { OpenProcess(PROCESS_SYNCHRONIZE, false, parent_pid) }) else {
                let _ = cmd_tx.blocking_send(SidecarCommand::Shutdown);
                return;
            };
            unsafe {
                let _ = WaitForSingleObject(handle, INFINITE);
                let _ = CloseHandle(handle);
            }
            let _ = cmd_tx.blocking_send(SidecarCommand::Shutdown);
        });
}

#[cfg(not(target_os = "windows"))]
fn spawn_parent_watchdog(_parent_pid: u32, _cmd_tx: mpsc::Sender<SidecarCommand>) {}

#[cfg(target_os = "windows")]
fn enable_windows_dpi_awareness() {
    use windows::Win32::UI::HiDpi::{
        SetProcessDpiAwarenessContext, DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2,
    };
    use windows::Win32::UI::WindowsAndMessaging::SetProcessDPIAware;
    unsafe {
        if SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2).is_err() {
            let _ = SetProcessDPIAware();
        }
    }
}

#[cfg(not(target_os = "windows"))]
fn enable_windows_dpi_awareness() {}

#[cfg(target_os = "windows")]
#[repr(C)]
struct ProcessPowerThrottlingState {
    version: u32,
    control_mask: u32,
    state_mask: u32,
}

#[cfg(target_os = "windows")]
struct WindowsTimerResolutionGuard(u32);

#[cfg(target_os = "windows")]
impl WindowsTimerResolutionGuard {
    fn acquire(period_ms: u32) -> Self {
        const PROCESS_POWER_THROTTLING: i32 = 4;
        const PROCESS_POWER_THROTTLING_CURRENT_VERSION: u32 = 1;
        const PROCESS_POWER_THROTTLING_EXECUTION_SPEED: u32 = 0x1;
        const PROCESS_POWER_THROTTLING_IGNORE_TIMER_RESOLUTION: u32 = 0x4;
        const ABOVE_NORMAL_PRIORITY_CLASS: u32 = 0x0000_8000;

        #[link(name = "kernel32")]
        unsafe extern "system" {
            fn GetCurrentProcess() -> *mut core::ffi::c_void;
            fn SetProcessInformation(
                h_process: *mut core::ffi::c_void,
                process_information_class: i32,
                process_information: *const core::ffi::c_void,
                process_information_size: u32,
            ) -> i32;
            fn SetPriorityClass(
                h_process: *mut core::ffi::c_void,
                dw_priority_class: u32,
            ) -> i32;
        }
        #[link(name = "winmm")]
        unsafe extern "system" {
            fn timeBeginPeriod(period: u32) -> u32;
        }

        let proc_handle = unsafe { GetCurrentProcess() };
        let timer_opt_out = ProcessPowerThrottlingState {
            version: PROCESS_POWER_THROTTLING_CURRENT_VERSION,
            control_mask: PROCESS_POWER_THROTTLING_IGNORE_TIMER_RESOLUTION,
            state_mask: 0,
        };
        let speed_opt_out = ProcessPowerThrottlingState {
            version: PROCESS_POWER_THROTTLING_CURRENT_VERSION,
            control_mask: PROCESS_POWER_THROTTLING_EXECUTION_SPEED,
            state_mask: 0,
        };
        unsafe {
            let _ = SetProcessInformation(
                proc_handle,
                PROCESS_POWER_THROTTLING,
                &timer_opt_out as *const _ as *const core::ffi::c_void,
                core::mem::size_of::<ProcessPowerThrottlingState>() as u32,
            );
            let _ = SetProcessInformation(
                proc_handle,
                PROCESS_POWER_THROTTLING,
                &speed_opt_out as *const _ as *const core::ffi::c_void,
                core::mem::size_of::<ProcessPowerThrottlingState>() as u32,
            );
            let _ = SetPriorityClass(proc_handle, ABOVE_NORMAL_PRIORITY_CLASS);
        }

        let ok = unsafe { timeBeginPeriod(period_ms) == 0 };
        Self(if ok { period_ms } else { 0 })
    }
}

#[cfg(target_os = "windows")]
impl Drop for WindowsTimerResolutionGuard {
    fn drop(&mut self) {
        if self.0 > 0 {
            #[link(name = "winmm")]
            unsafe extern "system" {
                fn timeEndPeriod(period: u32) -> u32;
            }
            unsafe {
                let _ = timeEndPeriod(self.0);
            }
        }
    }
}

#[cfg(not(target_os = "windows"))]
struct WindowsTimerResolutionGuard;

#[cfg(not(target_os = "windows"))]
impl WindowsTimerResolutionGuard {
    fn acquire(_period_ms: u32) -> Self {
        Self
    }
}

pub fn run_sidecar_cli() -> Result<(), String> {
    enable_windows_dpi_awareness();
    let _timer_guard = WindowsTimerResolutionGuard::acquire(1);
    static CRYPTO_INIT: std::sync::Once = std::sync::Once::new();
    CRYPTO_INIT.call_once(|| {
        str0m::crypto::from_feature_flags().install_process_default();
        let _ = rustls::crypto::ring::default_provider().install_default();
    });
    let args = SidecarCliArgs::parse_from(std::env::args().skip(1))?;
    let cfg = WebRtcSessionConfig {
        signaling_url: args.signaling_url,
        http_base_url: args.http_base_url,
        bearer_token: args.bearer_token,
        device_id: args.device_id,
        device_name: args.device_name,
        monitor_id: args.monitor_id,
        target_fps: args.target_fps,
        max_bitrate_kbps: args.max_bitrate_kbps,
        audio_enabled: args.audio_enabled,
        mute_local_audio: args.mute_local_audio,
    };

    let runtime = tokio::runtime::Builder::new_multi_thread()
        .enable_all()
        .build()
        .map_err(|e| format!("Failed to build tokio runtime: {e}"))?;

    runtime.block_on(async move {
        let (cmd_tx, cmd_rx) = mpsc::channel::<SidecarCommand>(64);

        if let Some(pid) = args.parent_pid {
            spawn_parent_watchdog(pid, cmd_tx.clone());
        }

        let stdin_tx = cmd_tx.clone();
        tokio::spawn(async move {
            let stdin = tokio::io::stdin();
            let mut lines = BufReader::new(stdin).lines();
            while let Ok(Some(line)) = lines.next_line().await {
                let trimmed = line.trim();
                if trimmed.is_empty() {
                    continue;
                }
                match serde_json::from_str::<SidecarCommand>(trimmed) {
                    Ok(cmd) => {
                        let is_shutdown = matches!(cmd, SidecarCommand::Shutdown);
                        if stdin_tx.send(cmd).await.is_err() || is_shutdown {
                            break;
                        }
                    }
                    Err(e) => {
                        emit_sidecar_event(&SidecarEvent::Error {
                            message: format!("Invalid sidecar command JSON: {e}"),
                        });
                    }
                }
            }
            let _ = stdin_tx.send(SidecarCommand::Shutdown).await;
        });

        run_webrtc_host_loop(cfg, cmd_rx).await
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn cli_args_parse_required_and_optional_flags() {
        let parsed = SidecarCliArgs::parse_from([
            "--parent-pid", "4242",
            "--signaling-url", "wss://example.com/api/v1/screen-stream/ws",
            "--http-base-url", "https://example.com",
            "--token", "tok123",
            "--device-id", "pc-01",
            "--device-name", "Workstation",
            "--target-fps", "120",
            "--max-bitrate-kbps", "24000",
            "--audio-enabled", "true",
            "--mute-local-audio", "false",
        ])
        .expect("parse ok");

        assert_eq!(parsed.parent_pid, Some(4242));
        assert_eq!(parsed.target_fps, 120);
        assert_eq!(parsed.max_bitrate_kbps, 24000);
        assert!(parsed.audio_enabled);
        assert!(!parsed.mute_local_audio);
    }
}
