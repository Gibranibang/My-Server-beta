//! Desktop capture engine for Windows host sidecar (`myserver-screen.exe`).
//!
//! Primary path: DXGI Desktop Duplication (`IDXGIOutput1::DuplicateOutput`) bound to the exact
//! GPU adapter that owns the target monitor (Hybrid GPU / Optimus safe).
//! Fallback path: GDI / WGC-compatible frame grabber when DXGI duplication is unavailable.
//! Handles multi-monitor negative coordinates, mixed DPI, secure desktop (UAC / Lock Screen)
//! detection, idle frame keepalive, and automatic recovery on `DXGI_ERROR_DEVICE_REMOVED` /
//! `DXGI_ERROR_ACCESS_LOST`.

use myserver_stream_proto::signaling::MonitorInfo;
use std::time::{Duration, Instant};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum CaptureBackendKind {
    DxgiDuplication,
    WgcFallback,
    SyntheticTest,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct VirtualDesktopBounds {
    pub min_x: i32,
    pub min_y: i32,
    pub width: u32,
    pub height: u32,
}

impl Default for VirtualDesktopBounds {
    fn default() -> Self {
        Self {
            min_x: 0,
            min_y: 0,
            width: 1920,
            height: 1080,
        }
    }
}

#[derive(Debug, Clone)]
pub struct CapturedFrame {
    pub width: u32,
    pub height: u32,
    pub stride: u32,
    pub bgra: Vec<u8>,
    pub capture_ms: f32,
    pub captured_at_ms: u64,
    pub monitor_id: String,
}

#[derive(Debug, Clone)]
pub struct CaptureConfig {
    pub monitor_id: Option<String>,
    pub target_fps: u32,
    pub idle_keepalive_ms: u64,
}

impl Default for CaptureConfig {
    fn default() -> Self {
        Self {
            monitor_id: None,
            target_fps: 60,
            idle_keepalive_ms: 500,
        }
    }
}

#[derive(Debug, Clone)]
pub enum CaptureEvent {
    Frame(CapturedFrame),
    IdleKeepalive,
    NoChange,
    SecureDesktopWarning { active: bool, reason: String },
    DeviceLostRecovering { attempt: u32, reason: String },
    MonitorsChanged(Vec<MonitorInfo>),
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CaptureError(pub String);

impl core::fmt::Display for CaptureError {
    fn fmt(&self, f: &mut core::fmt::Formatter<'_>) -> core::fmt::Result {
        f.write_str(&self.0)
    }
}

impl std::error::Error for CaptureError {}

/// Computes the combined bounding box across all attached monitors, preserving negative offsets.
pub fn compute_virtual_bounds(monitors: &[MonitorInfo]) -> VirtualDesktopBounds {
    if monitors.is_empty() {
        return VirtualDesktopBounds::default();
    }
    let mut min_x = i32::MAX;
    let mut min_y = i32::MAX;
    let mut max_x = i32::MIN;
    let mut max_y = i32::MIN;

    for mon in monitors {
        min_x = min_x.min(mon.x);
        min_y = min_y.min(mon.y);
        max_x = max_x.max(mon.x.saturating_add(mon.width as i32));
        max_y = max_y.max(mon.y.saturating_add(mon.height as i32));
    }

    VirtualDesktopBounds {
        min_x,
        min_y,
        width: max_x.saturating_sub(min_x).max(1) as u32,
        height: max_y.saturating_sub(min_y).max(1) as u32,
    }
}

/// Maps normalized `[0..65535]` coordinates within a specific monitor onto Win32
/// `MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK` coordinates (`0..65535` across virtual desktop).
pub fn map_norm_to_virtual_desktop(
    monitor: &MonitorInfo,
    virtual_bounds: &VirtualDesktopBounds,
    x_norm: u16,
    y_norm: u16,
) -> (i32, i32) {
    let vw = virtual_bounds.width.max(1) as f64;
    let vh = virtual_bounds.height.max(1) as f64;
    let mon_w = monitor.width.max(1) as f64;
    let mon_h = monitor.height.max(1) as f64;

    let nx = (x_norm as f64) / (u16::MAX as f64);
    let ny = (y_norm as f64) / (u16::MAX as f64);

    let px = (monitor.x as f64) + nx * (mon_w - 1.0).max(0.0);
    let py = (monitor.y as f64) + ny * (mon_h - 1.0).max(0.0);

    let abs_x = (((px - virtual_bounds.min_x as f64) / vw) * 65535.0)
        .round()
        .clamp(0.0, 65535.0) as i32;
    let abs_y = (((py - virtual_bounds.min_y as f64) / vh) * 65535.0)
        .round()
        .clamp(0.0, 65535.0) as i32;
    (abs_x, abs_y)
}

#[derive(Debug, Clone)]
pub struct RecoveryBackoff {
    attempt: u32,
}

impl Default for RecoveryBackoff {
    fn default() -> Self {
        Self::new()
    }
}

impl RecoveryBackoff {
    const STEPS_MS: [u64; 4] = [50, 150, 300, 500];

    pub fn new() -> Self {
        Self { attempt: 0 }
    }

    pub fn next_delay(&mut self) -> (u32, Duration) {
        let idx = (self.attempt as usize).min(Self::STEPS_MS.len() - 1);
        self.attempt = self.attempt.saturating_add(1);
        (self.attempt, Duration::from_millis(Self::STEPS_MS[idx]))
    }

    pub fn reset(&mut self) {
        self.attempt = 0;
    }

    pub fn attempts(&self) -> u32 {
        self.attempt
    }
}

#[derive(Debug, Clone)]
pub struct IdleKeepaliveTracker {
    interval_ms: u64,
    last_emit_ms: u64,
}

impl IdleKeepaliveTracker {
    pub fn new(interval_ms: u64) -> Self {
        Self {
            interval_ms: interval_ms.max(50),
            last_emit_ms: 0,
        }
    }

    pub fn on_frame(&mut self, now_ms: u64) {
        self.last_emit_ms = now_ms;
    }

    pub fn should_emit_keepalive(&mut self, now_ms: u64) -> bool {
        if now_ms.saturating_sub(self.last_emit_ms) >= self.interval_ms {
            self.last_emit_ms = now_ms;
            true
        } else {
            false
        }
    }
}

#[cfg(target_os = "windows")]
mod win {
    use super::*;
    use std::ffi::OsString;
    use std::os::windows::ffi::OsStringExt;
    use windows::core::{BOOL, Interface};
    use windows::Win32::Foundation::{E_ACCESSDENIED, HANDLE, HMODULE, LPARAM, RECT};
    use windows::Win32::Graphics::Direct3D::{D3D_DRIVER_TYPE_UNKNOWN, D3D_FEATURE_LEVEL_11_0};
    use windows::Win32::Graphics::Direct3D11::{
        D3D11CreateDevice, ID3D11Device, ID3D11DeviceContext, ID3D11Texture2D,
        D3D11_CPU_ACCESS_READ, D3D11_CREATE_DEVICE_BGRA_SUPPORT, D3D11_MAPPED_SUBRESOURCE,
        D3D11_MAP_READ, D3D11_SDK_VERSION, D3D11_TEXTURE2D_DESC, D3D11_USAGE_STAGING,
    };
    use windows::Win32::Graphics::Dxgi::{
        CreateDXGIFactory1, IDXGIAdapter1, IDXGIFactory1, IDXGIOutput, IDXGIOutput1,
        IDXGIOutputDuplication, DXGI_ERROR_ACCESS_LOST, DXGI_ERROR_DEVICE_REMOVED,
        DXGI_ERROR_DEVICE_RESET, DXGI_ERROR_SESSION_DISCONNECTED, DXGI_ERROR_UNSUPPORTED,
        DXGI_ERROR_WAIT_TIMEOUT, DXGI_OUTDUPL_FRAME_INFO,
    };
    use windows::Win32::Graphics::Gdi::{
        BitBlt, CreateCompatibleBitmap, CreateCompatibleDC, DeleteDC, DeleteObject,
        EnumDisplayMonitors, GetDC, GetDIBits, GetMonitorInfoW, ReleaseDC, SelectObject,
        BITMAPINFO, BITMAPINFOHEADER, BI_RGB, DIB_RGB_COLORS, HDC, HMONITOR, MONITORINFOEXW,
        SRCCOPY,
    };
    use windows::Win32::System::StationsAndDesktops::{
        CloseDesktop, GetUserObjectInformationW, OpenInputDesktop, DESKTOP_ACCESS_FLAGS, UOI_NAME,
    };
    use windows::Win32::UI::HiDpi::{GetDpiForMonitor, MDT_EFFECTIVE_DPI};
    use windows::Win32::UI::WindowsAndMessaging::MONITORINFOF_PRIMARY;

    const DESKTOP_READOBJECTS_FLAG: u32 = 0x0001;

    fn utf16_z_to_string(buf: &[u16]) -> String {
        let len = buf.iter().position(|&c| c == 0).unwrap_or(buf.len());
        OsString::from_wide(&buf[..len])
            .to_string_lossy()
            .into_owned()
    }

    unsafe extern "system" fn enum_monitor_proc(
        hmon: HMONITOR,
        _hdc: HDC,
        _rect: *mut RECT,
        data: LPARAM,
    ) -> BOOL {
        let list = unsafe { &mut *(data.0 as *mut Vec<MonitorInfo>) };
        let mut info = MONITORINFOEXW::default();
        info.monitorInfo.cbSize = core::mem::size_of::<MONITORINFOEXW>() as u32;
        if unsafe { GetMonitorInfoW(hmon, &mut info.monitorInfo as *mut _ as *mut _) }.as_bool() {
            let dev_name = utf16_z_to_string(&info.szDevice);
            let r = info.monitorInfo.rcMonitor;
            let width = r.right.saturating_sub(r.left).max(1) as u32;
            let height = r.bottom.saturating_sub(r.top).max(1) as u32;
            let is_primary = (info.monitorInfo.dwFlags & MONITORINFOF_PRIMARY) != 0;

            let mut dpi_x: u32 = 96;
            let mut dpi_y: u32 = 96;
            let _ = unsafe { GetDpiForMonitor(hmon, MDT_EFFECTIVE_DPI, &mut dpi_x, &mut dpi_y) };
            let dpi_scale = ((dpi_x.max(48) * 100) / 96).clamp(50, 400) as u16;

            let display_idx = list.len() + 1;
            let label = if is_primary {
                format!("Display {} (Primary)", display_idx)
            } else {
                format!("Display {}", display_idx)
            };

            list.push(MonitorInfo {
                id: dev_name,
                name: label,
                width,
                height,
                x: r.left,
                y: r.top,
                dpi_scale,
                is_primary,
            });
        }
        BOOL(1)
    }

    pub fn enumerate_monitors() -> Vec<MonitorInfo> {
        let mut list: Vec<MonitorInfo> = Vec::new();
        let ptr = (&mut list as *mut Vec<MonitorInfo>) as isize;
        let _ = unsafe { EnumDisplayMonitors(None, None, Some(enum_monitor_proc), LPARAM(ptr)) };
        if list.is_empty() {
            list.push(MonitorInfo {
                id: "PRIMARY".to_string(),
                name: "Display 1 (Primary)".to_string(),
                width: 1920,
                height: 1080,
                x: 0,
                y: 0,
                dpi_scale: 100,
                is_primary: true,
            });
        }
        list
    }

    /// Detects whether Windows is currently displaying a Secure Desktop (UAC prompt or Lock Screen).
    pub fn is_secure_desktop_active() -> Option<String> {
        let desktop_res =
            unsafe { OpenInputDesktop(Default::default(), false, DESKTOP_ACCESS_FLAGS(DESKTOP_READOBJECTS_FLAG)) };
        let desktop = match desktop_res {
            Ok(h) => h,
            Err(_) => {
                return Some(
                    "secure_desktop_warning: UAC or Lock Screen active (input desktop access denied)"
                        .to_string(),
                );
            }
        };

        let mut buf = [0u16; 128];
        let mut needed: u32 = 0;
        let ok = unsafe {
            GetUserObjectInformationW(
                HANDLE(desktop.0),
                UOI_NAME,
                Some(buf.as_mut_ptr() as *mut core::ffi::c_void),
                (buf.len() * 2) as u32,
                Some(&mut needed),
            )
        };
        let _ = unsafe { CloseDesktop(desktop) };

        if ok.is_ok() {
            let name = utf16_z_to_string(&buf);
            if name.eq_ignore_ascii_case("Winlogon") || name.eq_ignore_ascii_case("Screen-saver") {
                return Some(format!(
                    "secure_desktop_warning: Secure desktop '{}' active (UAC / Lock Screen)",
                    name
                ));
            }
        }
        None
    }

    struct DxgiDuplicationState {
        device: ID3D11Device,
        context: ID3D11DeviceContext,
        duplication: IDXGIOutputDuplication,
        staging: Option<ID3D11Texture2D>,
        staging_w: u32,
        staging_h: u32,
        adapter_name: String,
    }

    pub struct DesktopCapturer {
        config: CaptureConfig,
        monitors: Vec<MonitorInfo>,
        active_monitor: MonitorInfo,
        backend: CaptureBackendKind,
        dxgi: Option<DxgiDuplicationState>,
        backoff: RecoveryBackoff,
        idle_tracker: IdleKeepaliveTracker,
        last_secure_active: bool,
    }

    impl DesktopCapturer {
        pub fn new(config: CaptureConfig) -> Result<Self, CaptureError> {
            let monitors = enumerate_monitors();
            let active_monitor = pick_monitor(&monitors, config.monitor_id.as_deref());
            let idle_tracker = IdleKeepaliveTracker::new(config.idle_keepalive_ms);
            let mut capturer = Self {
                config,
                monitors,
                active_monitor,
                backend: CaptureBackendKind::WgcFallback,
                dxgi: None,
                backoff: RecoveryBackoff::new(),
                idle_tracker,
                last_secure_active: false,
            };
            let _ = capturer.try_init_dxgi();
            Ok(capturer)
        }

        pub fn backend_kind(&self) -> CaptureBackendKind {
            self.backend
        }

        pub fn adapter_name(&self) -> &str {
            self.dxgi
                .as_ref()
                .map(|d| d.adapter_name.as_str())
                .unwrap_or("GDI/WGC-Fallback")
        }

        pub fn monitors(&self) -> &[MonitorInfo] {
            &self.monitors
        }

        pub fn active_monitor(&self) -> &MonitorInfo {
            &self.active_monitor
        }

        pub fn virtual_bounds(&self) -> VirtualDesktopBounds {
            compute_virtual_bounds(&self.monitors)
        }

        pub fn refresh_monitors(&mut self) -> Vec<MonitorInfo> {
            self.monitors = enumerate_monitors();
            self.active_monitor = pick_monitor(&self.monitors, Some(&self.active_monitor.id));
            self.monitors.clone()
        }

        pub fn select_monitor(&mut self, monitor_id: &str) -> Result<MonitorInfo, CaptureError> {
            self.config.monitor_id = Some(monitor_id.to_string());
            self.monitors = enumerate_monitors();
            let picked = pick_monitor(&self.monitors, Some(monitor_id));
            self.active_monitor = picked.clone();
            self.dxgi = None;
            self.backend = CaptureBackendKind::WgcFallback;
            let _ = self.try_init_dxgi();
            Ok(picked)
        }

        fn try_init_dxgi(&mut self) -> Result<(), CaptureError> {
            let factory: IDXGIFactory1 = unsafe { CreateDXGIFactory1() }
                .map_err(|e| CaptureError(format!("CreateDXGIFactory1 failed: {e}")))?;

            let target_id = self.active_monitor.id.clone();
            let mut matched: Option<(IDXGIAdapter1, IDXGIOutput, String)> = None;
            let mut fallback_first: Option<(IDXGIAdapter1, IDXGIOutput, String)> = None;

            let mut adapter_idx = 0u32;
            while let Ok(adapter) = unsafe { factory.EnumAdapters1(adapter_idx) } {
                adapter_idx += 1;
                let adapter_desc = unsafe { adapter.GetDesc1() }.ok();
                let adapter_name = adapter_desc
                    .map(|d| utf16_z_to_string(&d.Description))
                    .unwrap_or_else(|| format!("GPU {}", adapter_idx));

                let mut output_idx = 0u32;
                while let Ok(output) = unsafe { adapter.EnumOutputs(output_idx) } {
                    output_idx += 1;
                    let dev_name = unsafe { output.GetDesc() }
                        .map(|d| utf16_z_to_string(&d.DeviceName))
                        .unwrap_or_default();
                    if fallback_first.is_none() {
                        fallback_first = Some((adapter.clone(), output.clone(), adapter_name.clone()));
                    }
                    if !target_id.is_empty() && dev_name.eq_ignore_ascii_case(&target_id) {
                        matched = Some((adapter.clone(), output.clone(), adapter_name.clone()));
                        break;
                    }
                }
                if matched.is_some() {
                    break;
                }
            }

            let (adapter, output, adapter_name) = matched
                .or(fallback_first)
                .ok_or_else(|| CaptureError("No DXGI output found".to_string()))?;

            let feature_levels = [D3D_FEATURE_LEVEL_11_0];
            let mut device_opt: Option<ID3D11Device> = None;
            let mut context_opt: Option<ID3D11DeviceContext> = None;
            unsafe {
                D3D11CreateDevice(
                    &adapter,
                    D3D_DRIVER_TYPE_UNKNOWN,
                    HMODULE::default(),
                    D3D11_CREATE_DEVICE_BGRA_SUPPORT,
                    Some(&feature_levels),
                    D3D11_SDK_VERSION,
                    Some(&mut device_opt),
                    None,
                    Some(&mut context_opt),
                )
            }
            .map_err(|e| CaptureError(format!("D3D11CreateDevice on adapter failed: {e}")))?;

            let device = device_opt.ok_or_else(|| CaptureError("Missing D3D11 device".into()))?;
            let context =
                context_opt.ok_or_else(|| CaptureError("Missing D3D11 context".into()))?;

            let output1: IDXGIOutput1 = output
                .cast()
                .map_err(|e| CaptureError(format!("IDXGIOutput1 cast failed: {e}")))?;

            let duplication = match unsafe { output1.DuplicateOutput(&device) } {
                Ok(dupl) => dupl,
                Err(e) => {
                    let code = e.code();
                    if code == E_ACCESSDENIED || code == DXGI_ERROR_UNSUPPORTED {
                        self.backend = CaptureBackendKind::WgcFallback;
                    }
                    return Err(CaptureError(format!("DuplicateOutput failed: {e}")));
                }
            };

            self.dxgi = Some(DxgiDuplicationState {
                device,
                context,
                duplication,
                staging: None,
                staging_w: 0,
                staging_h: 0,
                adapter_name,
            });
            self.backend = CaptureBackendKind::DxgiDuplication;
            self.backoff.reset();
            Ok(())
        }

        pub fn capture_next(&mut self, timeout_ms: u32, now_ms: u64) -> Result<CaptureEvent, CaptureError> {
            if let Some(reason) = is_secure_desktop_active() {
                if !self.last_secure_active {
                    self.last_secure_active = true;
                    return Ok(CaptureEvent::SecureDesktopWarning {
                        active: true,
                        reason,
                    });
                }
                if self.idle_tracker.should_emit_keepalive(now_ms) {
                    return Ok(CaptureEvent::IdleKeepalive);
                }
            } else if self.last_secure_active {
                self.last_secure_active = false;
                return Ok(CaptureEvent::SecureDesktopWarning {
                    active: false,
                    reason: String::new(),
                });
            }

            if self.dxgi.is_some() {
                match self.capture_dxgi_frame(timeout_ms, now_ms) {
                    Ok(Some(frame)) => {
                        self.idle_tracker.on_frame(now_ms);
                        return Ok(CaptureEvent::Frame(frame));
                    }
                    Ok(None) => {
                        if self.idle_tracker.should_emit_keepalive(now_ms) {
                            return Ok(CaptureEvent::IdleKeepalive);
                        }
                        return Ok(CaptureEvent::NoChange);
                    }
                    Err((attempt, reason)) => {
                        self.dxgi = None;
                        self.backend = CaptureBackendKind::WgcFallback;
                        let _ = self.try_init_dxgi();
                        return Ok(CaptureEvent::DeviceLostRecovering { attempt, reason });
                    }
                }
            }

            // Fallback capture path (WGC/GDI compatible) when DXGI duplication is unavailable.
            let frame = self.capture_gdi_fallback(now_ms)?;
            self.idle_tracker.on_frame(now_ms);
            Ok(CaptureEvent::Frame(frame))
        }

        fn capture_dxgi_frame(
            &mut self,
            timeout_ms: u32,
            now_ms: u64,
        ) -> Result<Option<CapturedFrame>, (u32, String)> {
            let started = Instant::now();
            let state = match self.dxgi.as_mut() {
                Some(s) => s,
                None => {
                    let (attempt, _delay) = self.backoff.next_delay();
                    return Err((attempt, "DXGI duplication not initialized".to_string()));
                }
            };

            let mut frame_info = DXGI_OUTDUPL_FRAME_INFO::default();
            let mut resource = None;
            let acquire = unsafe {
                state
                    .duplication
                    .AcquireNextFrame(timeout_ms, &mut frame_info, &mut resource)
            };

            if let Err(err) = acquire {
                let code = err.code();
                if code == DXGI_ERROR_WAIT_TIMEOUT {
                    return Ok(None);
                }
                if code == DXGI_ERROR_ACCESS_LOST
                    || code == DXGI_ERROR_DEVICE_REMOVED
                    || code == DXGI_ERROR_DEVICE_RESET
                    || code == DXGI_ERROR_SESSION_DISCONNECTED
                {
                    let (attempt, delay) = self.backoff.next_delay();
                    std::thread::sleep(delay);
                    return Err((attempt, format!("DXGI device lost/access lost: {err}")));
                }
                let (attempt, delay) = self.backoff.next_delay();
                std::thread::sleep(delay);
                return Err((attempt, format!("AcquireNextFrame failed: {err}")));
            }

            let res_obj = match resource {
                Some(r) => r,
                None => {
                    let _ = unsafe { state.duplication.ReleaseFrame() };
                    return Ok(None);
                }
            };

            let texture: ID3D11Texture2D = match res_obj.cast() {
                Ok(t) => t,
                Err(e) => {
                    let _ = unsafe { state.duplication.ReleaseFrame() };
                    let (attempt, _delay) = self.backoff.next_delay();
                    return Err((attempt, format!("Texture cast failed: {e}")));
                }
            };

            let mut desc = D3D11_TEXTURE2D_DESC::default();
            unsafe { texture.GetDesc(&mut desc) };

            if state.staging.is_none() || state.staging_w != desc.Width || state.staging_h != desc.Height {
                let mut staging_desc = desc;
                staging_desc.Usage = D3D11_USAGE_STAGING;
                staging_desc.BindFlags = 0;
                staging_desc.CPUAccessFlags = D3D11_CPU_ACCESS_READ.0 as u32;
                staging_desc.MiscFlags = 0;
                let mut staging_tex = None;
                if let Err(e) = unsafe { state.device.CreateTexture2D(&staging_desc, None, Some(&mut staging_tex)) } {
                    let _ = unsafe { state.duplication.ReleaseFrame() };
                    let (attempt, _delay) = self.backoff.next_delay();
                    return Err((attempt, format!("CreateTexture2D staging failed: {e}")));
                }
                state.staging = staging_tex;
                state.staging_w = desc.Width;
                state.staging_h = desc.Height;
            }

            let staging = state.staging.as_ref().unwrap();
            unsafe { state.context.CopyResource(staging, &texture) };

            let mut mapped = D3D11_MAPPED_SUBRESOURCE::default();
            if let Err(e) = unsafe { state.context.Map(staging, 0, D3D11_MAP_READ, 0, Some(&mut mapped)) } {
                let _ = unsafe { state.duplication.ReleaseFrame() };
                let (attempt, _delay) = self.backoff.next_delay();
                return Err((attempt, format!("Staging Map failed: {e}")));
            }

            let row_bytes = (desc.Width as usize) * 4;
            let total_bytes = row_bytes * (desc.Height as usize);
            let mut bgra = vec![0u8; total_bytes];
            let src_pitch = mapped.RowPitch as usize;
            let src_base = mapped.pData as *const u8;
            for y in 0..(desc.Height as usize) {
                let src_ptr = unsafe { src_base.add(y * src_pitch) };
                let dst_slice = &mut bgra[y * row_bytes..(y + 1) * row_bytes];
                unsafe { core::ptr::copy_nonoverlapping(src_ptr, dst_slice.as_mut_ptr(), row_bytes) };
            }

            unsafe {
                state.context.Unmap(staging, 0);
                let _ = state.duplication.ReleaseFrame();
            }

            self.backoff.reset();
            Ok(Some(CapturedFrame {
                width: desc.Width,
                height: desc.Height,
                stride: row_bytes as u32,
                bgra,
                capture_ms: started.elapsed().as_secs_f32() * 1000.0,
                captured_at_ms: now_ms,
                monitor_id: self.active_monitor.id.clone(),
            }))
        }

        pub fn capture_one_gdi_fallback(&self, now_ms: u64) -> Result<CapturedFrame, CaptureError> {
            self.capture_gdi_fallback(now_ms)
        }

        fn capture_gdi_fallback(&self, now_ms: u64) -> Result<CapturedFrame, CaptureError> {
            let started = Instant::now();
            let mon = &self.active_monitor;
            let w = mon.width.max(2) & !1;
            let h = mon.height.max(2) & !1;

            let screen_dc = unsafe { GetDC(None) };
            if screen_dc.is_invalid() {
                return Err(CaptureError("GetDC(None) failed".to_string()));
            }
            let mem_dc = unsafe { CreateCompatibleDC(Some(screen_dc)) };
            if mem_dc.is_invalid() {
                let _ = unsafe { ReleaseDC(None, screen_dc) };
                return Err(CaptureError("CreateCompatibleDC failed".to_string()));
            }
            let bmp = unsafe { CreateCompatibleBitmap(screen_dc, w as i32, h as i32) };
            if bmp.is_invalid() {
                let _ = unsafe { DeleteDC(mem_dc) };
                let _ = unsafe { ReleaseDC(None, screen_dc) };
                return Err(CaptureError("CreateCompatibleBitmap failed".to_string()));
            }

            let old = unsafe { SelectObject(mem_dc, bmp.into()) };
            let blit_ok = unsafe {
                BitBlt(mem_dc, 0, 0, w as i32, h as i32, Some(screen_dc), mon.x, mon.y, SRCCOPY)
            };

            let mut bgra = vec![0u8; (w as usize) * (h as usize) * 4];
            let mut bi = BITMAPINFO::default();
            bi.bmiHeader = BITMAPINFOHEADER {
                biSize: core::mem::size_of::<BITMAPINFOHEADER>() as u32,
                biWidth: w as i32,
                biHeight: -(h as i32), // top-down
                biPlanes: 1,
                biBitCount: 32,
                biCompression: BI_RGB.0,
                ..Default::default()
            };

            let rows = if blit_ok.is_ok() {
                unsafe {
                    GetDIBits(
                        mem_dc,
                        bmp,
                        0,
                        h,
                        Some(bgra.as_mut_ptr() as *mut core::ffi::c_void),
                        &mut bi,
                        DIB_RGB_COLORS,
                    )
                }
            } else {
                0
            };

            unsafe {
                SelectObject(mem_dc, old);
                let _ = DeleteObject(bmp.into());
                let _ = DeleteDC(mem_dc);
                let _ = ReleaseDC(None, screen_dc);
            }

            if rows == 0 {
                return Err(CaptureError("GDI/WGC fallback BitBlt/GetDIBits failed".to_string()));
            }

            Ok(CapturedFrame {
                width: w,
                height: h,
                stride: w * 4,
                bgra,
                capture_ms: started.elapsed().as_secs_f32() * 1000.0,
                captured_at_ms: now_ms,
                monitor_id: mon.id.clone(),
            })
        }
    }
}

#[cfg(not(target_os = "windows"))]
mod win {
    use super::*;

    pub fn enumerate_monitors() -> Vec<MonitorInfo> {
        vec![MonitorInfo {
            id: "DISPLAY_SYNTH_1".to_string(),
            name: "Display 1 (Primary)".to_string(),
            width: 1280,
            height: 720,
            x: 0,
            y: 0,
            dpi_scale: 100,
            is_primary: true,
        }]
    }

    pub fn is_secure_desktop_active() -> Option<String> {
        None
    }

    pub struct DesktopCapturer {
        config: CaptureConfig,
        monitors: Vec<MonitorInfo>,
        active_monitor: MonitorInfo,
        idle_tracker: IdleKeepaliveTracker,
    }

    impl DesktopCapturer {
        pub fn new(config: CaptureConfig) -> Result<Self, CaptureError> {
            let monitors = enumerate_monitors();
            let active_monitor = pick_monitor(&monitors, config.monitor_id.as_deref());
            let idle_tracker = IdleKeepaliveTracker::new(config.idle_keepalive_ms);
            Ok(Self {
                config,
                monitors,
                active_monitor,
                idle_tracker,
            })
        }

        pub fn backend_kind(&self) -> CaptureBackendKind {
            CaptureBackendKind::SyntheticTest
        }

        pub fn adapter_name(&self) -> &str {
            "Synthetic-NonWindows"
        }

        pub fn monitors(&self) -> &[MonitorInfo] {
            &self.monitors
        }

        pub fn active_monitor(&self) -> &MonitorInfo {
            &self.active_monitor
        }

        pub fn virtual_bounds(&self) -> VirtualDesktopBounds {
            compute_virtual_bounds(&self.monitors)
        }

        pub fn refresh_monitors(&mut self) -> Vec<MonitorInfo> {
            self.monitors.clone()
        }

        pub fn select_monitor(&mut self, monitor_id: &str) -> Result<MonitorInfo, CaptureError> {
            self.config.monitor_id = Some(monitor_id.to_string());
            let picked = pick_monitor(&self.monitors, Some(monitor_id));
            self.active_monitor = picked.clone();
            Ok(picked)
        }

        pub fn capture_one_gdi_fallback(&self, now_ms: u64) -> Result<CapturedFrame, CaptureError> {
            let w = self.active_monitor.width.min(64).max(2) & !1;
            let h = self.active_monitor.height.min(64).max(2) & !1;
            Ok(CapturedFrame {
                width: w,
                height: h,
                stride: w * 4,
                bgra: vec![0u8; (w as usize) * (h as usize) * 4],
                capture_ms: 0.1,
                captured_at_ms: now_ms,
                monitor_id: self.active_monitor.id.clone(),
            })
        }

        pub fn capture_next(&mut self, _timeout_ms: u32, now_ms: u64) -> Result<CaptureEvent, CaptureError> {
            if self.idle_tracker.should_emit_keepalive(now_ms) {
                return Ok(CaptureEvent::IdleKeepalive);
            }
            let w = self.active_monitor.width.min(64).max(2) & !1;
            let h = self.active_monitor.height.min(64).max(2) & !1;
            Ok(CaptureEvent::Frame(CapturedFrame {
                width: w,
                height: h,
                stride: w * 4,
                bgra: vec![0u8; (w as usize) * (h as usize) * 4],
                capture_ms: 0.1,
                captured_at_ms: now_ms,
                monitor_id: self.active_monitor.id.clone(),
            }))
        }
    }
}

pub fn pick_monitor(monitors: &[MonitorInfo], requested_id: Option<&str>) -> MonitorInfo {
    if let Some(req) = requested_id.map(str::trim).filter(|s| !s.is_empty()) {
        if let Some(found) = monitors.iter().find(|m| m.id.eq_ignore_ascii_case(req)) {
            return found.clone();
        }
    }
    if let Some(primary) = monitors.iter().find(|m| m.is_primary) {
        return primary.clone();
    }
    monitors.first().cloned().unwrap_or(MonitorInfo {
        id: "PRIMARY".to_string(),
        name: "Display 1 (Primary)".to_string(),
        width: 1920,
        height: 1080,
        x: 0,
        y: 0,
        dpi_scale: 100,
        is_primary: true,
    })
}

pub use win::{enumerate_monitors, is_secure_desktop_active, DesktopCapturer};

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn compute_virtual_bounds_supports_negative_offsets_and_mixed_dpi() {
        let monitors = vec![
            MonitorInfo {
                id: "LEFT".into(),
                name: "Left 1080p".into(),
                width: 1920,
                height: 1080,
                x: -1920,
                y: 0,
                dpi_scale: 100,
                is_primary: false,
            },
            MonitorInfo {
                id: "PRIMARY".into(),
                name: "Primary 4K".into(),
                width: 3840,
                height: 2160,
                x: 0,
                y: -200,
                dpi_scale: 150,
                is_primary: true,
            },
        ];
        let bounds = compute_virtual_bounds(&monitors);
        assert_eq!(bounds.min_x, -1920);
        assert_eq!(bounds.min_y, -200);
        assert_eq!(bounds.width, 5760);
        assert_eq!(bounds.height, 2160);

        let (lx, _ly) = map_norm_to_virtual_desktop(&monitors[0], &bounds, 0, 0);
        let (rx, _ry) = map_norm_to_virtual_desktop(&monitors[1], &bounds, u16::MAX, u16::MAX);
        assert_eq!(lx, 0);
        assert!(rx > 65000);
    }

    #[test]
    fn recovery_backoff_caps_at_500ms() {
        let mut backoff = RecoveryBackoff::new();
        assert_eq!(backoff.next_delay(), (1, Duration::from_millis(50)));
        assert_eq!(backoff.next_delay(), (2, Duration::from_millis(150)));
        assert_eq!(backoff.next_delay(), (3, Duration::from_millis(300)));
        assert_eq!(backoff.next_delay(), (4, Duration::from_millis(500)));
        assert_eq!(backoff.next_delay(), (5, Duration::from_millis(500)));
        backoff.reset();
        assert_eq!(backoff.attempts(), 0);
    }

    #[test]
    fn idle_keepalive_fires_only_after_interval() {
        let mut tracker = IdleKeepaliveTracker::new(500);
        tracker.on_frame(1000);
        assert!(!tracker.should_emit_keepalive(1499));
        assert!(tracker.should_emit_keepalive(1500));
        assert!(!tracker.should_emit_keepalive(1600));
    }
}
