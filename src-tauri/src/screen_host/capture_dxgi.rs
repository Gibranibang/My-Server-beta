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
    WindowCapture,
    WgcFallback,
    SyntheticTest,
}

pub const WINDOW_SOURCE_PREFIX: &str = "win:";

/// Returns true if a stream source ID refers to an application window (`win:0x...`).
pub fn is_window_source(source_id: &str) -> bool {
    source_id.trim().starts_with(WINDOW_SOURCE_PREFIX)
}

/// Formats a Win32 `HWND` as a stable hex stream source ID.
pub fn format_window_source_id(hwnd: isize) -> String {
    format!("{WINDOW_SOURCE_PREFIX}0x{:x}", hwnd as usize)
}

/// Parses a `win:0x...` stream source ID back into a non-zero `HWND` integer value.
pub fn parse_window_hwnd(source_id: &str) -> Option<isize> {
    let trimmed = source_id.trim();
    let rest = trimmed.strip_prefix(WINDOW_SOURCE_PREFIX)?;
    let hex = rest
        .strip_prefix("0x")
        .or_else(|| rest.strip_prefix("0X"))
        .unwrap_or(rest);
    let val = usize::from_str_radix(hex, 16).ok()?;
    if val == 0 {
        return None;
    }
    Some(val as isize)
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

#[derive(Debug, Clone, Default)]
pub struct CursorShapeState {
    pub visible: bool,
    pub x: i32,
    pub y: i32,
    pub shape_type: u32,
    pub width: u32,
    pub height: u32,
    pub pitch: u32,
    pub hotspot_x: i32,
    pub hotspot_y: i32,
    pub data: Vec<u8>,
}

pub const POINTER_SHAPE_MONOCHROME: u32 = 0x1;
pub const POINTER_SHAPE_COLOR: u32 = 0x2;
pub const POINTER_SHAPE_MASKED_COLOR: u32 = 0x4;

/// Composites a DXGI hardware cursor snapshot onto a packed BGRA frame buffer.
/// Bounds-checks all coordinates so cursors near screen edges never panic or corrupt memory.
pub fn composite_cursor_bgra(
    bgra: &mut [u8],
    frame_w: u32,
    frame_h: u32,
    stride: u32,
    cursor: &CursorShapeState,
) {
    if !cursor.visible || cursor.width == 0 || cursor.height == 0 || cursor.data.is_empty() {
        return;
    }
    let fw = frame_w as i32;
    let fh = frame_h as i32;
    let stride_usize = stride as usize;
    let draw_x = cursor.x.saturating_sub(cursor.hotspot_x);
    let draw_y = cursor.y.saturating_sub(cursor.hotspot_y);

    match cursor.shape_type {
        POINTER_SHAPE_COLOR => {
            let pitch = cursor.pitch as usize;
            for cy in 0..cursor.height {
                let dy = draw_y.saturating_add(cy as i32);
                if dy < 0 || dy >= fh {
                    continue;
                }
                let src_row = (cy as usize).saturating_mul(pitch);
                let dst_row = (dy as usize).saturating_mul(stride_usize);
                for cx in 0..cursor.width {
                    let dx = draw_x.saturating_add(cx as i32);
                    if dx < 0 || dx >= fw {
                        continue;
                    }
                    let si = src_row.saturating_add((cx as usize) * 4);
                    let di = dst_row.saturating_add((dx as usize) * 4);
                    if si + 4 > cursor.data.len() || di + 4 > bgra.len() {
                        continue;
                    }
                    let sb = cursor.data[si] as u32;
                    let sg = cursor.data[si + 1] as u32;
                    let sr = cursor.data[si + 2] as u32;
                    let sa = cursor.data[si + 3] as u32;
                    if sa == 0 {
                        continue;
                    }
                    if sa == 255 {
                        bgra[di] = sb as u8;
                        bgra[di + 1] = sg as u8;
                        bgra[di + 2] = sr as u8;
                        bgra[di + 3] = 255;
                    } else {
                        let inv = 255 - sa;
                        bgra[di] = ((sb * sa + (bgra[di] as u32) * inv + 127) / 255) as u8;
                        bgra[di + 1] = ((sg * sa + (bgra[di + 1] as u32) * inv + 127) / 255) as u8;
                        bgra[di + 2] = ((sr * sa + (bgra[di + 2] as u32) * inv + 127) / 255) as u8;
                        bgra[di + 3] = 255;
                    }
                }
            }
        }
        POINTER_SHAPE_MASKED_COLOR => {
            let pitch = cursor.pitch as usize;
            for cy in 0..cursor.height {
                let dy = draw_y.saturating_add(cy as i32);
                if dy < 0 || dy >= fh {
                    continue;
                }
                let src_row = (cy as usize).saturating_mul(pitch);
                let dst_row = (dy as usize).saturating_mul(stride_usize);
                for cx in 0..cursor.width {
                    let dx = draw_x.saturating_add(cx as i32);
                    if dx < 0 || dx >= fw {
                        continue;
                    }
                    let si = src_row.saturating_add((cx as usize) * 4);
                    let di = dst_row.saturating_add((dx as usize) * 4);
                    if si + 4 > cursor.data.len() || di + 4 > bgra.len() {
                        continue;
                    }
                    let sb = cursor.data[si];
                    let sg = cursor.data[si + 1];
                    let sr = cursor.data[si + 2];
                    let mask = cursor.data[si + 3];
                    if mask == 0xFF {
                        bgra[di] ^= sb;
                        bgra[di + 1] ^= sg;
                        bgra[di + 2] ^= sr;
                    } else {
                        bgra[di] = sb;
                        bgra[di + 1] = sg;
                        bgra[di + 2] = sr;
                        bgra[di + 3] = 255;
                    }
                }
            }
        }
        POINTER_SHAPE_MONOCHROME => {
            let half_h = cursor.height / 2;
            let pitch = cursor.pitch as usize;
            if half_h == 0 || pitch == 0 {
                return;
            }
            for cy in 0..half_h {
                let dy = draw_y.saturating_add(cy as i32);
                if dy < 0 || dy >= fh {
                    continue;
                }
                let and_row = (cy as usize).saturating_mul(pitch);
                let xor_row = ((cy + half_h) as usize).saturating_mul(pitch);
                let dst_row = (dy as usize).saturating_mul(stride_usize);
                for cx in 0..cursor.width {
                    let dx = draw_x.saturating_add(cx as i32);
                    if dx < 0 || dx >= fw {
                        continue;
                    }
                    let byte_off = (cx as usize) / 8;
                    let bit_shift = 7 - (cx & 7);
                    let and_idx = and_row.saturating_add(byte_off);
                    let xor_idx = xor_row.saturating_add(byte_off);
                    let di = dst_row.saturating_add((dx as usize) * 4);
                    if and_idx >= cursor.data.len()
                        || xor_idx >= cursor.data.len()
                        || di + 4 > bgra.len()
                    {
                        continue;
                    }
                    let and_bit = (cursor.data[and_idx] >> bit_shift) & 1;
                    let xor_bit = (cursor.data[xor_idx] >> bit_shift) & 1;
                    match (and_bit, xor_bit) {
                        (0, 0) => {
                            bgra[di] = 0;
                            bgra[di + 1] = 0;
                            bgra[di + 2] = 0;
                            bgra[di + 3] = 255;
                        }
                        (0, 1) => {
                            bgra[di] = 255;
                            bgra[di + 1] = 255;
                            bgra[di + 2] = 255;
                            bgra[di + 3] = 255;
                        }
                        (1, 1) => {
                            bgra[di] = !bgra[di];
                            bgra[di + 1] = !bgra[di + 1];
                            bgra[di + 2] = !bgra[di + 2];
                            bgra[di + 3] = 255;
                        }
                        _ => {}
                    }
                }
            }
        }
        _ => {}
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

/// Builds a comparable signature for monitor hotplug/geometry/DPI change detection.
pub fn monitor_signature(monitors: &[MonitorInfo]) -> Vec<(String, u32, u32, i32, i32, u16, bool)> {
    monitors
        .iter()
        .map(|m| (m.id.clone(), m.width, m.height, m.x, m.y, m.dpi_scale, m.is_primary))
        .collect()
}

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
    use windows::Win32::Foundation::{E_ACCESSDENIED, HANDLE, HMODULE, HWND, LPARAM, POINT, RECT};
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
        DXGI_ERROR_WAIT_TIMEOUT, DXGI_OUTDUPL_FRAME_INFO, DXGI_OUTDUPL_POINTER_SHAPE_INFO,
    };
    use windows::Win32::Graphics::Gdi::{
        BitBlt, CreateCompatibleBitmap, CreateCompatibleDC, DeleteDC, DeleteObject,
        EnumDisplayMonitors, GetDC, GetDIBits, GetMonitorInfoW, ReleaseDC, SelectObject,
        BITMAPINFO, BITMAPINFOHEADER, BI_RGB, DIB_RGB_COLORS, HDC, HGDIOBJ, HMONITOR,
        MONITORINFOEXW, SRCCOPY,
    };
    use windows::Win32::System::StationsAndDesktops::{
        CloseDesktop, GetUserObjectInformationW, OpenInputDesktop, DESKTOP_ACCESS_FLAGS, UOI_NAME,
    };
    use windows::Win32::UI::HiDpi::{GetDpiForMonitor, MDT_EFFECTIVE_DPI};
    use windows::Win32::UI::WindowsAndMessaging::{
        EnumWindows, GetCursorPos, GetWindowLongW, GetWindowRect, GetWindowTextW, IsIconic,
        IsWindowVisible, GWL_EXSTYLE, MONITORINFOF_PRIMARY, WS_EX_TOOLWINDOW,
    };

    const DESKTOP_READOBJECTS_FLAG: u32 = 0x0001;
    const PW_RENDERFULLCONTENT: u32 = 0x0000_0002;
    const MAX_CAPTURABLE_WINDOWS: usize = 24;

    #[repr(C)]
    struct CursorInfoRaw {
        cb_size: u32,
        flags: u32,
        h_cursor: *mut core::ffi::c_void,
        pt_x: i32,
        pt_y: i32,
    }

    #[repr(C)]
    struct IconInfoRaw {
        f_icon: i32,
        x_hotspot: u32,
        y_hotspot: u32,
        hbm_mask: *mut core::ffi::c_void,
        hbm_color: *mut core::ffi::c_void,
    }

    #[link(name = "user32")]
    unsafe extern "system" {
        fn PrintWindow(hwnd: HWND, hdcblt: HDC, nflags: u32) -> BOOL;
        fn GetCursorInfo(pci: *mut CursorInfoRaw) -> BOOL;
        fn GetIconInfo(hicon: *mut core::ffi::c_void, piconinfo: *mut IconInfoRaw) -> BOOL;
        fn DrawIconEx(
            hdc: HDC,
            x_left: i32,
            y_top: i32,
            hicon: *mut core::ffi::c_void,
            cx_width: i32,
            cy_width: i32,
            istep: u32,
            hbr: *mut core::ffi::c_void,
            di_flags: u32,
        ) -> BOOL;
    }

    fn draw_gdi_cursor_onto_dc(
        mem_dc: HDC,
        origin_x: i32,
        origin_y: i32,
        width: i32,
        height: i32,
    ) {
        const CURSOR_SHOWING_FLAG: u32 = 0x0000_0001;
        const DI_NORMAL_FLAG: u32 = 0x0003;
        const DI_DEFAULTSIZE_FLAG: u32 = 0x0008;

        let mut ci = CursorInfoRaw {
            cb_size: core::mem::size_of::<CursorInfoRaw>() as u32,
            flags: 0,
            h_cursor: core::ptr::null_mut(),
            pt_x: 0,
            pt_y: 0,
        };
        if !unsafe { GetCursorInfo(&mut ci) }.as_bool() {
            return;
        }
        if (ci.flags & CURSOR_SHOWING_FLAG) == 0 || ci.h_cursor.is_null() {
            return;
        }

        let mut hot_x = 0i32;
        let mut hot_y = 0i32;
        let mut icon_info = IconInfoRaw {
            f_icon: 0,
            x_hotspot: 0,
            y_hotspot: 0,
            hbm_mask: core::ptr::null_mut(),
            hbm_color: core::ptr::null_mut(),
        };
        if unsafe { GetIconInfo(ci.h_cursor, &mut icon_info) }.as_bool() {
            hot_x = icon_info.x_hotspot as i32;
            hot_y = icon_info.y_hotspot as i32;
            if !icon_info.hbm_mask.is_null() {
                let _ = unsafe { DeleteObject(HGDIOBJ(icon_info.hbm_mask)) };
            }
            if !icon_info.hbm_color.is_null() {
                let _ = unsafe { DeleteObject(HGDIOBJ(icon_info.hbm_color)) };
            }
        }

        let draw_x = ci.pt_x.saturating_sub(origin_x).saturating_sub(hot_x);
        let draw_y = ci.pt_y.saturating_sub(origin_y).saturating_sub(hot_y);
        if draw_x < -128 || draw_y < -128 || draw_x > width + 128 || draw_y > height + 128 {
            return;
        }
        let _ = unsafe {
            DrawIconEx(
                mem_dc,
                draw_x,
                draw_y,
                ci.h_cursor,
                0,
                0,
                0,
                core::ptr::null_mut(),
                DI_NORMAL_FLAG | DI_DEFAULTSIZE_FLAG,
            )
        };
    }

    unsafe extern "system" fn enum_window_proc(hwnd: HWND, data: LPARAM) -> BOOL {
        let list = unsafe { &mut *(data.0 as *mut Vec<MonitorInfo>) };
        if list.len() >= MAX_CAPTURABLE_WINDOWS {
            return BOOL(0);
        }
        if !unsafe { IsWindowVisible(hwnd) }.as_bool() || unsafe { IsIconic(hwnd) }.as_bool() {
            return BOOL(1);
        }
        let ex_style = unsafe { GetWindowLongW(hwnd, GWL_EXSTYLE) };
        if (ex_style & (WS_EX_TOOLWINDOW.0 as i32)) != 0 {
            return BOOL(1);
        }
        let mut title_buf = [0u16; 256];
        let title_len = unsafe { GetWindowTextW(hwnd, &mut title_buf) };
        if title_len <= 0 {
            return BOOL(1);
        }
        let raw_title = String::from_utf16_lossy(&title_buf[..title_len as usize]);
        let trimmed = raw_title.trim();
        if trimmed.is_empty()
            || trimmed.eq_ignore_ascii_case("Program Manager")
            || trimmed.eq_ignore_ascii_case("Windows Input Experience")
        {
            return BOOL(1);
        }
        let mut rect = RECT::default();
        if unsafe { GetWindowRect(hwnd, &mut rect) }.is_err() {
            return BOOL(1);
        }
        let raw_w = rect.right.saturating_sub(rect.left);
        let raw_h = rect.bottom.saturating_sub(rect.top);
        if raw_w < 120 || raw_h < 80 {
            return BOOL(1);
        }
        let w = (raw_w as u32) & !1;
        let h = (raw_h as u32) & !1;
        let label_title: String = trimmed.chars().take(52).collect();
        let id = format_window_source_id(hwnd.0 as isize);
        list.push(MonitorInfo {
            id,
            name: format!("[App] {label_title}"),
            width: w.max(64),
            height: h.max(64),
            x: rect.left,
            y: rect.top,
            dpi_scale: 100,
            is_primary: false,
        });
        BOOL(1)
    }

    pub fn enumerate_capturable_windows() -> Vec<MonitorInfo> {
        let mut list: Vec<MonitorInfo> = Vec::new();
        let ptr = (&mut list as *mut Vec<MonitorInfo>) as isize;
        let _ = unsafe { EnumWindows(Some(enum_window_proc), LPARAM(ptr)) };
        list
    }

    pub fn enumerate_stream_sources() -> Vec<MonitorInfo> {
        let mut sources = enumerate_monitors();
        sources.extend(enumerate_capturable_windows());
        sources
    }

    fn query_window_monitor_info(hwnd_val: isize) -> Option<MonitorInfo> {
        let hwnd = HWND(hwnd_val as *mut core::ffi::c_void);
        if !unsafe { IsWindowVisible(hwnd) }.as_bool() || unsafe { IsIconic(hwnd) }.as_bool() {
            return None;
        }
        let mut rect = RECT::default();
        if unsafe { GetWindowRect(hwnd, &mut rect) }.is_err() {
            return None;
        }
        let raw_w = rect.right.saturating_sub(rect.left);
        let raw_h = rect.bottom.saturating_sub(rect.top);
        if raw_w < 64 || raw_h < 64 {
            return None;
        }
        let mut title_buf = [0u16; 256];
        let title_len = unsafe { GetWindowTextW(hwnd, &mut title_buf) };
        let label_title = if title_len > 0 {
            let t = String::from_utf16_lossy(&title_buf[..title_len as usize]);
            t.trim().chars().take(52).collect::<String>()
        } else {
            "Window".to_string()
        };
        Some(MonitorInfo {
            id: format_window_source_id(hwnd_val),
            name: format!("[App] {label_title}"),
            width: ((raw_w as u32) & !1).max(64),
            height: ((raw_h as u32) & !1).max(64),
            x: rect.left,
            y: rect.top,
            dpi_scale: 100,
            is_primary: false,
        })
    }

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
        clean_bgra: Vec<u8>,
        clean_w: u32,
        clean_h: u32,
        cursor: CursorShapeState,
        adapter_name: String,
    }

    pub struct DesktopCapturer {
        config: CaptureConfig,
        monitors: Vec<MonitorInfo>,
        active_monitor: MonitorInfo,
        active_window_hwnd: Option<isize>,
        last_cursor: Option<CursorShapeState>,
        backend: CaptureBackendKind,
        dxgi: Option<DxgiDuplicationState>,
        backoff: RecoveryBackoff,
        next_dxgi_retry_ms: u64,
        last_monitor_check_ms: u64,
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
                active_window_hwnd: None,
                last_cursor: None,
                backend: CaptureBackendKind::WgcFallback,
                dxgi: None,
                backoff: RecoveryBackoff::new(),
                next_dxgi_retry_ms: 0,
                last_monitor_check_ms: 0,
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
            if self.active_window_hwnd.is_some() {
                return "WindowCapture/PrintWindow";
            }
            self.dxgi
                .as_ref()
                .map(|d| d.adapter_name.as_str())
                .unwrap_or("GDI/WGC-Fallback")
        }

        pub fn monitors(&self) -> &[MonitorInfo] {
            &self.monitors
        }

        pub fn stream_sources(&self) -> Vec<MonitorInfo> {
            let mut sources = self.monitors.clone();
            sources.extend(enumerate_capturable_windows());
            sources
        }

        pub fn active_monitor(&self) -> &MonitorInfo {
            &self.active_monitor
        }

        pub fn virtual_bounds(&self) -> VirtualDesktopBounds {
            compute_virtual_bounds(&self.monitors)
        }

        pub fn refresh_monitors(&mut self) -> Vec<MonitorInfo> {
            self.monitors = enumerate_monitors();
            if self.active_window_hwnd.is_none() {
                self.active_monitor = pick_monitor(&self.monitors, Some(&self.active_monitor.id));
            }
            self.monitors.clone()
        }

        pub fn select_monitor(&mut self, monitor_id: &str) -> Result<MonitorInfo, CaptureError> {
            self.config.monitor_id = Some(monitor_id.to_string());
            if let Some(hwnd_val) = parse_window_hwnd(monitor_id) {
                let win_info = query_window_monitor_info(hwnd_val)
                    .ok_or_else(|| CaptureError(format!("Window source '{monitor_id}' is unavailable")))?;
                self.monitors = enumerate_monitors();
                self.dxgi = None;
                self.next_dxgi_retry_ms = 0;
                self.active_window_hwnd = Some(hwnd_val);
                self.active_monitor = win_info.clone();
                self.backend = CaptureBackendKind::WindowCapture;
                return Ok(win_info);
            }
            self.active_window_hwnd = None;
            self.monitors = enumerate_monitors();
            let picked = pick_monitor(&self.monitors, Some(monitor_id));
            self.active_monitor = picked.clone();
            self.dxgi = None;
            self.next_dxgi_retry_ms = 0;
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

            let (adapter, output, adapter_name) = if let Some(m) = matched {
                m
            } else if target_id.is_empty() || target_id.eq_ignore_ascii_case("PRIMARY") {
                fallback_first.ok_or_else(|| CaptureError("No DXGI output found".to_string()))?
            } else {
                return Err(CaptureError(format!(
                    "Requested DXGI output '{target_id}' not found"
                )));
            };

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
                clean_bgra: Vec::new(),
                clean_w: 0,
                clean_h: 0,
                cursor: CursorShapeState::default(),
                adapter_name,
            });
            self.backend = CaptureBackendKind::DxgiDuplication;
            self.backoff.reset();
            self.next_dxgi_retry_ms = 0;
            Ok(())
        }

        pub fn capture_next(&mut self, timeout_ms: u32, now_ms: u64) -> Result<CaptureEvent, CaptureError> {
            self.capture_next_into(timeout_ms, now_ms, None)
        }

        fn maybe_detect_monitor_hotplug(&mut self, now_ms: u64, force: bool) -> Option<Vec<MonitorInfo>> {
            if !force && now_ms.saturating_sub(self.last_monitor_check_ms) < 2000 {
                return None;
            }
            self.last_monitor_check_ms = now_ms;
            let latest = enumerate_monitors();
            if monitor_signature(&latest) != monitor_signature(&self.monitors) {
                self.monitors = latest;
                if self.active_window_hwnd.is_none() {
                    self.active_monitor = pick_monitor(&self.monitors, Some(&self.active_monitor.id));
                    self.dxgi = None;
                    self.next_dxgi_retry_ms = 0;
                }
                return Some(self.stream_sources());
            }
            None
        }

        fn capture_window_frame_into(
            &mut self,
            hwnd_val: isize,
            now_ms: u64,
            recycle_buf: Option<Vec<u8>>,
        ) -> Result<CaptureEvent, CaptureError> {
            let started = Instant::now();
            let Some(win_info) = query_window_monitor_info(hwnd_val) else {
                // Window closed or minimized; gracefully return to primary display capture.
                self.active_window_hwnd = None;
                self.monitors = enumerate_monitors();
                self.active_monitor = pick_monitor(&self.monitors, None);
                self.dxgi = None;
                self.next_dxgi_retry_ms = 0;
                self.backend = CaptureBackendKind::WgcFallback;
                return Ok(CaptureEvent::MonitorsChanged(self.stream_sources()));
            };

            let resized = win_info.width != self.active_monitor.width
                || win_info.height != self.active_monitor.height;
            self.active_monitor = win_info.clone();
            if resized {
                return Ok(CaptureEvent::MonitorsChanged(self.stream_sources()));
            }

            let w = win_info.width;
            let h = win_info.height;
            let hwnd = HWND(hwnd_val as *mut core::ffi::c_void);
            let screen_dc = unsafe { GetDC(None) };
            if screen_dc.is_invalid() {
                return Err(CaptureError("GetDC(None) failed for window capture".to_string()));
            }
            let mem_dc = unsafe { CreateCompatibleDC(Some(screen_dc)) };
            if mem_dc.is_invalid() {
                let _ = unsafe { ReleaseDC(None, screen_dc) };
                return Err(CaptureError("CreateCompatibleDC failed for window capture".to_string()));
            }
            let bmp = unsafe { CreateCompatibleBitmap(screen_dc, w as i32, h as i32) };
            if bmp.is_invalid() {
                let _ = unsafe { DeleteDC(mem_dc) };
                let _ = unsafe { ReleaseDC(None, screen_dc) };
                return Err(CaptureError("CreateCompatibleBitmap failed for window capture".to_string()));
            }

            let old = unsafe { SelectObject(mem_dc, bmp.into()) };
            let printed = unsafe { PrintWindow(hwnd, mem_dc, PW_RENDERFULLCONTENT) }.as_bool();
            let blit_ok = if printed {
                true
            } else {
                unsafe {
                    BitBlt(
                        mem_dc,
                        0,
                        0,
                        w as i32,
                        h as i32,
                        Some(screen_dc),
                        win_info.x,
                        win_info.y,
                        SRCCOPY,
                    )
                }
                .is_ok()
            };

            let total_bytes = (w as usize) * (h as usize) * 4;
            let mut bgra = recycle_buf.unwrap_or_else(|| Vec::with_capacity(total_bytes));
            if bgra.len() != total_bytes {
                bgra.resize(total_bytes, 0);
            }
            if blit_ok && self.last_cursor.is_none() {
                draw_gdi_cursor_onto_dc(mem_dc, win_info.x, win_info.y, w as i32, h as i32);
            }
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

            let rows = if blit_ok {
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
                return Err(CaptureError("Window capture PrintWindow/BitBlt failed".to_string()));
            }

            if let Some(mut cur) = self.last_cursor.clone() {
                let mut pt = POINT::default();
                if unsafe { GetCursorPos(&mut pt) }.is_ok() {
                    cur.visible = true;
                    cur.x = pt.x.saturating_sub(win_info.x);
                    cur.y = pt.y.saturating_sub(win_info.y);
                    composite_cursor_bgra(&mut bgra, w, h, w * 4, &cur);
                }
            }

            self.idle_tracker.on_frame(now_ms);
            Ok(CaptureEvent::Frame(CapturedFrame {
                width: w,
                height: h,
                stride: w * 4,
                bgra,
                capture_ms: started.elapsed().as_secs_f32() * 1000.0,
                captured_at_ms: now_ms,
                monitor_id: win_info.id,
            }))
        }

        pub fn capture_next_into(
            &mut self,
            timeout_ms: u32,
            now_ms: u64,
            recycle_buf: Option<Vec<u8>>,
        ) -> Result<CaptureEvent, CaptureError> {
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
                return Ok(CaptureEvent::NoChange);
            } else if self.last_secure_active {
                self.last_secure_active = false;
                self.dxgi = None;
                self.next_dxgi_retry_ms = 0;
                return Ok(CaptureEvent::SecureDesktopWarning {
                    active: false,
                    reason: String::new(),
                });
            }

            if let Some(hwnd_val) = self.active_window_hwnd {
                return self.capture_window_frame_into(hwnd_val, now_ms, recycle_buf);
            }

            if let Some(monitors) = self.maybe_detect_monitor_hotplug(now_ms, false) {
                return Ok(CaptureEvent::MonitorsChanged(monitors));
            }

            if self.dxgi.is_none() && now_ms >= self.next_dxgi_retry_ms {
                if self.try_init_dxgi().is_err() {
                    let (attempt, delay) = self.backoff.next_delay();
                    let retry_ms = if attempt >= 4 {
                        1500
                    } else {
                        delay.as_millis() as u64
                    };
                    self.next_dxgi_retry_ms = now_ms.saturating_add(retry_ms);
                }
            }

            if self.dxgi.is_some() {
                match self.capture_dxgi_frame(timeout_ms, now_ms, recycle_buf) {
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
                    Err((attempt, delay, reason)) => {
                        self.dxgi = None;
                        self.backend = CaptureBackendKind::WgcFallback;
                        if let Some(monitors) = self.maybe_detect_monitor_hotplug(now_ms, true) {
                            return Ok(CaptureEvent::MonitorsChanged(monitors));
                        }
                        let retry_ms = if attempt >= 4 {
                            1500
                        } else {
                            delay.as_millis() as u64
                        };
                        self.next_dxgi_retry_ms = now_ms.saturating_add(retry_ms);
                        return Ok(CaptureEvent::DeviceLostRecovering { attempt, reason });
                    }
                }
            }

            // Fallback capture path (WGC/GDI compatible) while DXGI duplication recovers.
            let frame = self.capture_gdi_fallback_into(now_ms, recycle_buf)?;
            self.idle_tracker.on_frame(now_ms);
            Ok(CaptureEvent::Frame(frame))
        }

        fn capture_dxgi_frame(
            &mut self,
            timeout_ms: u32,
            now_ms: u64,
            recycle_buf: Option<Vec<u8>>,
        ) -> Result<Option<CapturedFrame>, (u32, Duration, String)> {
            let started = Instant::now();
            let state = match self.dxgi.as_mut() {
                Some(s) => s,
                None => {
                    let (attempt, delay) = self.backoff.next_delay();
                    return Err((attempt, delay, "DXGI duplication not initialized".to_string()));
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
                    return Err((attempt, delay, format!("DXGI device lost/access lost: {err}")));
                }
                let (attempt, delay) = self.backoff.next_delay();
                return Err((attempt, delay, format!("AcquireNextFrame failed: {err}")));
            }

            let mouse_updated = frame_info.LastMouseUpdateTime != 0;
            if mouse_updated {
                state.cursor.visible = frame_info.PointerPosition.Visible.as_bool();
                state.cursor.x = frame_info.PointerPosition.Position.x;
                state.cursor.y = frame_info.PointerPosition.Position.y;
                if frame_info.PointerShapeBufferSize > 0 {
                    let buf_size = frame_info.PointerShapeBufferSize as usize;
                    if state.cursor.data.len() < buf_size {
                        state.cursor.data.resize(buf_size, 0);
                    }
                    let mut req_size = 0u32;
                    let mut shape_info = DXGI_OUTDUPL_POINTER_SHAPE_INFO::default();
                    let shape_res = unsafe {
                        state.duplication.GetFramePointerShape(
                            frame_info.PointerShapeBufferSize,
                            state.cursor.data.as_mut_ptr() as *mut core::ffi::c_void,
                            &mut req_size,
                            &mut shape_info,
                        )
                    };
                    if shape_res.is_ok() {
                        state.cursor.shape_type = shape_info.Type;
                        state.cursor.width = shape_info.Width;
                        state.cursor.height = shape_info.Height;
                        state.cursor.pitch = shape_info.Pitch;
                        state.cursor.hotspot_x = shape_info.HotSpot.x;
                        state.cursor.hotspot_y = shape_info.HotSpot.y;
                    }
                }
            }

            // Mouse-only update: re-composite cursor over clean cached frame so pointer moves smoothly.
            if frame_info.LastPresentTime == 0 {
                let _ = unsafe { state.duplication.ReleaseFrame() };
                if mouse_updated && state.clean_w > 0 && state.clean_h > 0 && !state.clean_bgra.is_empty() {
                    let w = state.clean_w;
                    let h = state.clean_h;
                    let row_bytes = (w as usize) * 4;
                    let total_bytes = row_bytes * (h as usize);
                    if state.clean_bgra.len() == total_bytes {
                        let mut bgra = recycle_buf.unwrap_or_else(|| Vec::with_capacity(total_bytes));
                        if bgra.len() != total_bytes {
                            bgra.resize(total_bytes, 0);
                        }
                        bgra.copy_from_slice(&state.clean_bgra);
                        composite_cursor_bgra(&mut bgra, w, h, row_bytes as u32, &state.cursor);
                        self.backoff.reset();
                        return Ok(Some(CapturedFrame {
                            width: w,
                            height: h,
                            stride: row_bytes as u32,
                            bgra,
                            capture_ms: started.elapsed().as_secs_f32() * 1000.0,
                            captured_at_ms: now_ms,
                            monitor_id: self.active_monitor.id.clone(),
                        }));
                    }
                }
                return Ok(None);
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
                    let (attempt, delay) = self.backoff.next_delay();
                    return Err((attempt, delay, format!("Texture cast failed: {e}")));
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
                    let (attempt, delay) = self.backoff.next_delay();
                    return Err((attempt, delay, format!("CreateTexture2D staging failed: {e}")));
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
                let (attempt, delay) = self.backoff.next_delay();
                return Err((attempt, delay, format!("Staging Map failed: {e}")));
            }

            let row_bytes = (desc.Width as usize) * 4;
            let total_bytes = row_bytes * (desc.Height as usize);
            if state.clean_bgra.len() != total_bytes {
                state.clean_bgra.resize(total_bytes, 0);
            }
            let src_pitch = mapped.RowPitch as usize;
            let src_base = mapped.pData as *const u8;
            for y in 0..(desc.Height as usize) {
                let src_ptr = unsafe { src_base.add(y * src_pitch) };
                let dst_slice = &mut state.clean_bgra[y * row_bytes..(y + 1) * row_bytes];
                unsafe { core::ptr::copy_nonoverlapping(src_ptr, dst_slice.as_mut_ptr(), row_bytes) };
            }

            unsafe {
                state.context.Unmap(staging, 0);
                let _ = state.duplication.ReleaseFrame();
            }

            state.clean_w = desc.Width;
            state.clean_h = desc.Height;

            let mut bgra = recycle_buf.unwrap_or_else(|| Vec::with_capacity(total_bytes));
            if bgra.len() != total_bytes {
                bgra.resize(total_bytes, 0);
            }
            bgra.copy_from_slice(&state.clean_bgra);
            composite_cursor_bgra(&mut bgra, desc.Width, desc.Height, row_bytes as u32, &state.cursor);
            let cursor_snapshot = if state.cursor.width > 0 && !state.cursor.data.is_empty() {
                Some(state.cursor.clone())
            } else {
                None
            };

            self.backoff.reset();
            if cursor_snapshot.is_some() {
                self.last_cursor = cursor_snapshot;
            }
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
            self.capture_gdi_fallback_into(now_ms, None)
        }

        fn capture_gdi_fallback_into(
            &self,
            now_ms: u64,
            recycle_buf: Option<Vec<u8>>,
        ) -> Result<CapturedFrame, CaptureError> {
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
            if blit_ok.is_ok() {
                draw_gdi_cursor_onto_dc(mem_dc, mon.x, mon.y, w as i32, h as i32);
            }

            let total_bytes = (w as usize) * (h as usize) * 4;
            let mut bgra = recycle_buf.unwrap_or_else(|| Vec::with_capacity(total_bytes));
            if bgra.len() != total_bytes {
                bgra.resize(total_bytes, 0);
            }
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

    pub fn enumerate_capturable_windows() -> Vec<MonitorInfo> {
        Vec::new()
    }

    pub fn enumerate_stream_sources() -> Vec<MonitorInfo> {
        enumerate_monitors()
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

        pub fn stream_sources(&self) -> Vec<MonitorInfo> {
            self.monitors.clone()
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

        pub fn capture_next(&mut self, timeout_ms: u32, now_ms: u64) -> Result<CaptureEvent, CaptureError> {
            self.capture_next_into(timeout_ms, now_ms, None)
        }

        pub fn capture_next_into(
            &mut self,
            _timeout_ms: u32,
            now_ms: u64,
            recycle_buf: Option<Vec<u8>>,
        ) -> Result<CaptureEvent, CaptureError> {
            if self.idle_tracker.should_emit_keepalive(now_ms) {
                return Ok(CaptureEvent::IdleKeepalive);
            }
            let w = self.active_monitor.width.min(64).max(2) & !1;
            let h = self.active_monitor.height.min(64).max(2) & !1;
            let total = (w as usize) * (h as usize) * 4;
            let mut bgra = recycle_buf.unwrap_or_else(|| Vec::with_capacity(total));
            bgra.clear();
            bgra.resize(total, 0);
            Ok(CaptureEvent::Frame(CapturedFrame {
                width: w,
                height: h,
                stride: w * 4,
                bgra,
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

pub use win::{
    enumerate_capturable_windows, enumerate_monitors, enumerate_stream_sources,
    is_secure_desktop_active, DesktopCapturer,
};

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

    #[test]
    fn composite_cursor_supports_color_masked_and_monochrome_with_clipping() {
        let mut buf = vec![10u8; 4 * 4 * 4];
        let color_cursor = CursorShapeState {
            visible: true,
            x: 3,
            y: 3,
            shape_type: POINTER_SHAPE_COLOR,
            width: 2,
            height: 2,
            pitch: 8,
            hotspot_x: 0,
            hotspot_y: 0,
            data: vec![
                0, 0, 255, 255, 0, 255, 0, 0,
                255, 0, 0, 255, 255, 255, 255, 255,
            ],
        };
        composite_cursor_bgra(&mut buf, 4, 4, 16, &color_cursor);
        let p33 = (3 * 4 + 3) * 4;
        assert_eq!(&buf[p33..p33 + 4], &[0, 0, 255, 255]);

        let mut mono_buf = vec![0x10u8; 4 * 4 * 4];
        let mono_cursor = CursorShapeState {
            visible: true,
            x: 1,
            y: 1,
            shape_type: POINTER_SHAPE_MONOCHROME,
            width: 2,
            height: 2, // 1px AND + 1px XOR
            pitch: 1,
            hotspot_x: 0,
            hotspot_y: 0,
            // pixel 0: AND=0, XOR=1 (white); pixel 1: AND=1, XOR=1 (invert)
            data: vec![0b0100_0000, 0b1100_0000],
        };
        composite_cursor_bgra(&mut mono_buf, 4, 4, 16, &mono_cursor);
        let p11 = (1 * 4 + 1) * 4;
        let p21 = (1 * 4 + 2) * 4;
        assert_eq!(&mono_buf[p11..p11 + 4], &[255, 255, 255, 255]);
        assert_eq!(&mono_buf[p21..p21 + 4], &[0xEF, 0xEF, 0xEF, 255]);

        let mut masked_buf = vec![0xAAu8; 4 * 4 * 4];
        let masked_cursor = CursorShapeState {
            visible: true,
            x: 0,
            y: 0,
            shape_type: POINTER_SHAPE_MASKED_COLOR,
            width: 2,
            height: 1,
            pitch: 8,
            hotspot_x: 0,
            hotspot_y: 0,
            data: vec![1, 2, 3, 0, 0xFF, 0x00, 0xAA, 0xFF],
        };
        composite_cursor_bgra(&mut masked_buf, 4, 4, 16, &masked_cursor);
        assert_eq!(&masked_buf[0..4], &[1, 2, 3, 255]);
        assert_eq!(&masked_buf[4..7], &[0x55, 0xAA, 0x00]);
    }

    #[test]
    fn monitor_signature_detects_hotplug_and_resolution_changes() {
        let a = vec![MonitorInfo {
            id: "D1".into(),
            name: "Display 1".into(),
            width: 1920,
            height: 1080,
            x: 0,
            y: 0,
            dpi_scale: 100,
            is_primary: true,
        }];
        let mut b = a.clone();
        assert_eq!(monitor_signature(&a), monitor_signature(&b));
        b[0].width = 2560;
        assert_ne!(monitor_signature(&a), monitor_signature(&b));
    }

    #[test]
    fn window_source_id_round_trips_and_rejects_invalid() {
        let id = format_window_source_id(0x12AB34);
        assert!(is_window_source(&id));
        assert_eq!(parse_window_hwnd(&id), Some(0x12AB34));
        assert!(!is_window_source("PRIMARY"));
        assert_eq!(parse_window_hwnd("PRIMARY"), None);
        assert_eq!(parse_window_hwnd("win:0x0"), None);
    }
}
