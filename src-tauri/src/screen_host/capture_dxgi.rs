//! Desktop capture engine for Windows host sidecar (`myserver-screen.exe`).
//!
//! Primary path: DXGI Desktop Duplication (`IDXGIOutput1::DuplicateOutput`) bound to the exact
//! GPU adapter that owns the target monitor (Hybrid GPU / Optimus safe).
//! Fallback path: GDI / WGC-compatible frame grabber when DXGI duplication is unavailable.
//! Handles multi-monitor negative coordinates, mixed DPI, secure desktop (UAC / Lock Screen)
//! detection, idle frame keepalive, and automatic recovery on `DXGI_ERROR_DEVICE_REMOVED` /
//! `DXGI_ERROR_ACCESS_LOST`.

use myserver_stream_proto::signaling::MonitorInfo;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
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
    pub gpu_nv12: Option<GpuNv12Surface>,
    pub capture_ms: f32,
    pub captured_at_ms: u64,
    pub captured_at: Instant,
    pub is_mouse_only: bool,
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

/// Maps normalized `[0..65535]` coordinates within a specific monitor onto physical
/// virtual-screen pixel coordinates `(x, y)` for Win32 touch/pointer injection
/// (`POINTER_INFO::ptPixelLocation`), preserving negative multi-monitor offsets.
pub fn map_norm_to_virtual_pixels(
    monitor: &MonitorInfo,
    x_norm: u16,
    y_norm: u16,
) -> (i32, i32) {
    let mon_w = monitor.width.max(1) as f64;
    let mon_h = monitor.height.max(1) as f64;
    let nx = (x_norm as f64) / (u16::MAX as f64);
    let ny = (y_norm as f64) / (u16::MAX as f64);

    let min_x = monitor.x;
    let max_x = monitor.x.saturating_add((monitor.width.max(1) - 1) as i32);
    let min_y = monitor.y;
    let max_y = monitor.y.saturating_add((monitor.height.max(1) - 1) as i32);

    let px = ((monitor.x as f64) + nx * (mon_w - 1.0).max(0.0)).round() as i32;
    let py = ((monitor.y as f64) + ny * (mon_h - 1.0).max(0.0)).round() as i32;
    (px.clamp(min_x, max_x), py.clamp(min_y, max_y))
}

/// Converts physical virtual-screen coordinates `(px, py)` (where primary monitor top-left is
/// `(0, 0)` and left/top monitors are negative) into `InjectSyntheticPointerInput` coordinates
/// relative to the virtual screen's top-left origin `(SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN)`.
pub fn map_screen_px_to_synthetic_virtual_px(
    px: i32,
    py: i32,
    virtual_origin_x: i32,
    virtual_origin_y: i32,
) -> (i32, i32) {
    (
        px.saturating_sub(virtual_origin_x),
        py.saturating_sub(virtual_origin_y),
    )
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

/// RAII lease guarding one GPU NV12 ring slot until both `CapturedFrame` and any
/// in-flight MFT encoder submission drop their `Arc<GpuNv12Lease>` clones.
#[derive(Debug)]
pub struct GpuNv12Lease {
    in_use: Arc<AtomicBool>,
}

impl GpuNv12Lease {
    pub fn acquire(in_use: &Arc<AtomicBool>) -> Option<Arc<Self>> {
        if in_use
            .compare_exchange(false, true, Ordering::Acquire, Ordering::Relaxed)
            .is_ok()
        {
            Some(Arc::new(Self {
                in_use: Arc::clone(in_use),
            }))
        } else {
            None
        }
    }
}

impl Drop for GpuNv12Lease {
    fn drop(&mut self) {
        self.in_use.store(false, Ordering::Release);
    }
}

/// Backoff before retrying D3D11 GPU Zero-Copy converter creation/blit after a transient error.
pub fn gpu_converter_retry_backoff_ms(fail_count: u32) -> u64 {
    if fail_count >= 5 { 15_000 } else { 2_000 }
}

/// Decides whether a DXGI mouse-only update (`LastPresentTime == 0`) should trigger a
/// cursor re-blit. Suppressed while real video/game frames are presenting within
/// `frame_period` so high-Hz mice never steal capture budget from active games, while
/// still keeping idle desktop cursor movement smooth at `target_fps`.
pub fn should_emit_mouse_only(
    now: Instant,
    last_real_present_at: Option<Instant>,
    last_mouse_emit_at: Option<Instant>,
    frame_period: Duration,
) -> bool {
    if let Some(real_at) = last_real_present_at {
        if now.saturating_duration_since(real_at) < frame_period {
            return false;
        }
    }
    if let Some(mouse_at) = last_mouse_emit_at {
        if now.saturating_duration_since(mouse_at) < frame_period {
            return false;
        }
    }
    true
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
        D3D11CreateDevice, ID3D11Device, ID3D11DeviceContext, ID3D11Multithread,
        ID3D11Resource, ID3D11Texture2D, ID3D11VideoContext, ID3D11VideoDevice,
        ID3D11VideoProcessor, ID3D11VideoProcessorEnumerator, ID3D11VideoProcessorInputView,
        ID3D11VideoProcessorOutputView, D3D11_BIND_RENDER_TARGET, D3D11_CPU_ACCESS_READ,
        D3D11_CREATE_DEVICE_BGRA_SUPPORT, D3D11_CREATE_DEVICE_VIDEO_SUPPORT,
        D3D11_MAPPED_SUBRESOURCE, D3D11_MAP_READ, D3D11_SDK_VERSION, D3D11_TEX2D_VPIV,
        D3D11_TEX2D_VPOV, D3D11_TEXTURE2D_DESC, D3D11_USAGE_DEFAULT, D3D11_USAGE_STAGING,
        D3D11_VIDEO_FRAME_FORMAT_PROGRESSIVE, D3D11_VIDEO_PROCESSOR_CAPS,
        D3D11_VIDEO_PROCESSOR_COLOR_SPACE, D3D11_VIDEO_PROCESSOR_CONTENT_DESC, D3D11_VIDEO_PROCESSOR_INPUT_VIEW_DESC,
        D3D11_VIDEO_PROCESSOR_INPUT_VIEW_DESC_0, D3D11_VIDEO_PROCESSOR_OUTPUT_VIEW_DESC,
        D3D11_VIDEO_PROCESSOR_OUTPUT_VIEW_DESC_0, D3D11_VIDEO_PROCESSOR_STREAM,
        D3D11_VIDEO_USAGE_OPTIMAL_SPEED, D3D11_VPIV_DIMENSION_TEXTURE2D,
        D3D11_VPOV_DIMENSION_TEXTURE2D,
    };
    use windows::Win32::Graphics::Dxgi::{
        CreateDXGIFactory1, IDXGIAdapter1, IDXGIDevice, IDXGIFactory1, IDXGIOutput, IDXGIOutput1,
        IDXGIOutputDuplication, DXGI_ERROR_ACCESS_LOST, DXGI_ERROR_DEVICE_REMOVED,
        DXGI_ERROR_DEVICE_RESET, DXGI_ERROR_SESSION_DISCONNECTED, DXGI_ERROR_UNSUPPORTED,
        DXGI_ERROR_WAIT_TIMEOUT, DXGI_OUTDUPL_FRAME_INFO, DXGI_OUTDUPL_POINTER_SHAPE_INFO,
    };
    use windows::Win32::Graphics::Dxgi::Common::{
        DXGI_FORMAT, DXGI_FORMAT_B8G8R8A8_UNORM, DXGI_FORMAT_B8G8R8A8_UNORM_SRGB,
        DXGI_FORMAT_NV12, DXGI_RATIONAL, DXGI_SAMPLE_DESC,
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
    const NV12_RING_SLOTS: usize = 8;

    #[derive(Debug, Clone)]
    pub struct SharedD3D11Device {
        pub device: ID3D11Device,
        pub adapter_luid: u64,
    }

    #[derive(Debug, Clone)]
    pub struct GpuNv12Surface {
        pub texture: ID3D11Texture2D,
        pub width: u32,
        pub height: u32,
        pub lease: Arc<GpuNv12Lease>,
    }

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

    const CURSOR_TEX_SIZE: u32 = 128;

    fn rasterize_cursor_to_bgra(
        cursor: &CursorShapeState,
        out: &mut [u8],
        tex_size: u32,
    ) -> (u32, u32) {
        let ts = tex_size as usize;
        let needed = ts * ts * 4;
        if out.len() < needed {
            return (0, 0);
        }
        out[..needed].fill(0);
        if cursor.width == 0 || cursor.height == 0 || cursor.data.is_empty() {
            return (0, 0);
        }
        let max_w = cursor.width.min(tex_size);
        let pitch = cursor.pitch as usize;

        match cursor.shape_type {
            POINTER_SHAPE_COLOR => {
                let max_h = cursor.height.min(tex_size);
                for cy in 0..max_h {
                    let src_row = (cy as usize).saturating_mul(pitch);
                    let dst_row = (cy as usize) * ts * 4;
                    for cx in 0..max_w {
                        let si = src_row.saturating_add((cx as usize) * 4);
                        let di = dst_row + (cx as usize) * 4;
                        if si + 4 > cursor.data.len() {
                            continue;
                        }
                        out[di] = cursor.data[si];
                        out[di + 1] = cursor.data[si + 1];
                        out[di + 2] = cursor.data[si + 2];
                        out[di + 3] = cursor.data[si + 3];
                    }
                }
                (max_w, max_h)
            }
            POINTER_SHAPE_MASKED_COLOR => {
                let max_h = cursor.height.min(tex_size);
                for cy in 0..max_h {
                    let src_row = (cy as usize).saturating_mul(pitch);
                    let dst_row = (cy as usize) * ts * 4;
                    for cx in 0..max_w {
                        let si = src_row.saturating_add((cx as usize) * 4);
                        let di = dst_row + (cx as usize) * 4;
                        if si + 4 > cursor.data.len() {
                            continue;
                        }
                        let mask = cursor.data[si + 3];
                        if mask == 0xFF {
                            out[di] = 0;
                            out[di + 1] = 0;
                            out[di + 2] = 0;
                            out[di + 3] = 0;
                        } else {
                            out[di] = cursor.data[si];
                            out[di + 1] = cursor.data[si + 1];
                            out[di + 2] = cursor.data[si + 2];
                            out[di + 3] = 255;
                        }
                    }
                }
                (max_w, max_h)
            }
            POINTER_SHAPE_MONOCHROME => {
                let half_h = (cursor.height / 2).min(tex_size);
                if half_h == 0 || pitch == 0 {
                    return (0, 0);
                }
                for cy in 0..half_h {
                    let and_row = (cy as usize).saturating_mul(pitch);
                    let xor_row = ((cy as usize) + (cursor.height as usize / 2)).saturating_mul(pitch);
                    let dst_row = (cy as usize) * ts * 4;
                    for cx in 0..max_w {
                        let byte_off = (cx as usize) / 8;
                        let bit_shift = 7 - (cx & 7);
                        let and_idx = and_row.saturating_add(byte_off);
                        let xor_idx = xor_row.saturating_add(byte_off);
                        let di = dst_row + (cx as usize) * 4;
                        if and_idx >= cursor.data.len() || xor_idx >= cursor.data.len() {
                            continue;
                        }
                        let and_bit = (cursor.data[and_idx] >> bit_shift) & 1;
                        let xor_bit = (cursor.data[xor_idx] >> bit_shift) & 1;
                        match (and_bit, xor_bit) {
                            (0, 0) => {
                                out[di] = 0;
                                out[di + 1] = 0;
                                out[di + 2] = 0;
                                out[di + 3] = 255;
                            }
                            (0, 1) | (1, 1) => {
                                out[di] = 255;
                                out[di + 1] = 255;
                                out[di + 2] = 255;
                                out[di + 3] = 255;
                            }
                            _ => {}
                        }
                    }
                }
                (max_w, half_h)
            }
            _ => (0, 0),
        }
    }

    struct Nv12RingSlot {
        texture: ID3D11Texture2D,
        output_view: ID3D11VideoProcessorOutputView,
        in_use: Arc<AtomicBool>,
    }

    enum BlitError {
        SlotsBusy,
        Fatal(String),
    }

    struct GpuCursorOverlay {
        resource: ID3D11Resource,
        input_view: ID3D11VideoProcessorInputView,
        buf: Vec<u8>,
        cursor_w: u32,
        cursor_h: u32,
        uploaded_shape_gen: u64,
    }

    struct GpuZeroCopyConverter {
        src_w: u32,
        src_h: u32,
        src_fmt: DXGI_FORMAT,
        out_w: u32,
        out_h: u32,
        video_context: ID3D11VideoContext,
        video_processor: ID3D11VideoProcessor,
        clean_bgra: ID3D11Texture2D,
        clean_input_view: ID3D11VideoProcessorInputView,
        cursor_overlay: Option<GpuCursorOverlay>,
        nv12_ring: Vec<Nv12RingSlot>,
        next_slot: usize,
        has_clean_frame: bool,
    }

    impl GpuZeroCopyConverter {
        fn new(
            device: &ID3D11Device,
            context: &ID3D11DeviceContext,
            src_w: u32,
            src_h: u32,
            src_fmt: DXGI_FORMAT,
            fps: u32,
        ) -> Result<Self, String> {
            if src_w < 16 || src_h < 16 {
                return Err(format!("Unsupported zero-copy size {src_w}x{src_h}"));
            }
            if src_fmt != DXGI_FORMAT_B8G8R8A8_UNORM && src_fmt != DXGI_FORMAT_B8G8R8A8_UNORM_SRGB {
                return Err(format!("Unsupported DXGI format {:?} for zero-copy", src_fmt));
            }
            let out_w = src_w & !1;
            let out_h = src_h & !1;

            let video_device: ID3D11VideoDevice = device
                .cast()
                .map_err(|e| format!("ID3D11VideoDevice cast failed: {e}"))?;
            let video_context: ID3D11VideoContext = context
                .cast()
                .map_err(|e| format!("ID3D11VideoContext cast failed: {e}"))?;

            let rate = DXGI_RATIONAL {
                Numerator: fps.clamp(15, 240),
                Denominator: 1,
            };
            let content_desc = D3D11_VIDEO_PROCESSOR_CONTENT_DESC {
                InputFrameFormat: D3D11_VIDEO_FRAME_FORMAT_PROGRESSIVE,
                InputFrameRate: rate,
                InputWidth: src_w,
                InputHeight: src_h,
                OutputFrameRate: rate,
                OutputWidth: out_w,
                OutputHeight: out_h,
                Usage: D3D11_VIDEO_USAGE_OPTIMAL_SPEED,
            };

            let enumerator: ID3D11VideoProcessorEnumerator =
                unsafe { video_device.CreateVideoProcessorEnumerator(&content_desc) }
                    .map_err(|e| format!("CreateVideoProcessorEnumerator failed: {e}"))?;
            let video_processor: ID3D11VideoProcessor =
                unsafe { video_device.CreateVideoProcessor(&enumerator, 0) }
                    .map_err(|e| format!("CreateVideoProcessor failed: {e}"))?;

            // Input: BT.709 RGB full range (0..255); Output: BT.709 YCbCr limited range (16..235).
            let in_cs = D3D11_VIDEO_PROCESSOR_COLOR_SPACE {
                _bitfield: (1u32 << 2) | (2u32 << 4),
            };
            let out_cs = D3D11_VIDEO_PROCESSOR_COLOR_SPACE {
                _bitfield: (1u32 << 2) | (1u32 << 4),
            };
            unsafe {
                video_context.VideoProcessorSetStreamColorSpace(&video_processor, 0, &in_cs);
                video_context.VideoProcessorSetOutputColorSpace(&video_processor, &out_cs);
            }

            let clean_desc = D3D11_TEXTURE2D_DESC {
                Width: src_w,
                Height: src_h,
                MipLevels: 1,
                ArraySize: 1,
                Format: src_fmt,
                SampleDesc: DXGI_SAMPLE_DESC {
                    Count: 1,
                    Quality: 0,
                },
                Usage: D3D11_USAGE_DEFAULT,
                BindFlags: D3D11_BIND_RENDER_TARGET.0 as u32,
                CPUAccessFlags: 0,
                MiscFlags: 0,
            };
            let mut clean_opt: Option<ID3D11Texture2D> = None;
            unsafe { device.CreateTexture2D(&clean_desc, None, Some(&mut clean_opt)) }
                .map_err(|e| format!("CreateTexture2D clean_bgra failed: {e}"))?;
            let clean_bgra = clean_opt.ok_or_else(|| "clean_bgra texture missing".to_string())?;
            let clean_res: ID3D11Resource = clean_bgra
                .cast()
                .map_err(|e| format!("clean_bgra ID3D11Resource cast failed: {e}"))?;

            let iv_desc = D3D11_VIDEO_PROCESSOR_INPUT_VIEW_DESC {
                FourCC: 0,
                ViewDimension: D3D11_VPIV_DIMENSION_TEXTURE2D,
                Anonymous: D3D11_VIDEO_PROCESSOR_INPUT_VIEW_DESC_0 {
                    Texture2D: D3D11_TEX2D_VPIV {
                        MipSlice: 0,
                        ArraySlice: 0,
                    },
                },
            };
            let mut iv_opt: Option<ID3D11VideoProcessorInputView> = None;
            unsafe {
                video_device.CreateVideoProcessorInputView(
                    &clean_res,
                    &enumerator,
                    &iv_desc,
                    Some(&mut iv_opt),
                )
            }
            .map_err(|e| format!("CreateVideoProcessorInputView failed: {e}"))?;
            let clean_input_view =
                iv_opt.ok_or_else(|| "clean_input_view missing".to_string())?;

            let mut vp_caps = D3D11_VIDEO_PROCESSOR_CAPS::default();
            let supports_cursor_stream = unsafe { enumerator.GetVideoProcessorCaps(&mut vp_caps) }
                .is_ok()
                && vp_caps.MaxInputStreams >= 2
                && vp_caps.MaxStreamStates >= 2;
            let cursor_overlay = if supports_cursor_stream {
                let cursor_desc = D3D11_TEXTURE2D_DESC {
                    Width: CURSOR_TEX_SIZE,
                    Height: CURSOR_TEX_SIZE,
                    MipLevels: 1,
                    ArraySize: 1,
                    Format: DXGI_FORMAT_B8G8R8A8_UNORM,
                    SampleDesc: DXGI_SAMPLE_DESC {
                        Count: 1,
                        Quality: 0,
                    },
                    Usage: D3D11_USAGE_DEFAULT,
                    BindFlags: D3D11_BIND_RENDER_TARGET.0 as u32,
                    CPUAccessFlags: 0,
                    MiscFlags: 0,
                };
                let mut ctex_opt: Option<ID3D11Texture2D> = None;
                if unsafe { device.CreateTexture2D(&cursor_desc, None, Some(&mut ctex_opt)) }.is_ok() {
                    if let Some(ctex) = ctex_opt {
                        if let Ok(cres) = ctex.cast::<ID3D11Resource>() {
                            let mut civ_opt: Option<ID3D11VideoProcessorInputView> = None;
                            if unsafe {
                                video_device.CreateVideoProcessorInputView(
                                    &cres,
                                    &enumerator,
                                    &iv_desc,
                                    Some(&mut civ_opt),
                                )
                            }
                            .is_ok()
                            {
                                if let Some(civ) = civ_opt {
                                    unsafe {
                                        video_context.VideoProcessorSetStreamColorSpace(
                                            &video_processor,
                                            1,
                                            &in_cs,
                                        );
                                    }
                                    Some(GpuCursorOverlay {
                                        resource: cres,
                                        input_view: civ,
                                        buf: vec![0u8; (CURSOR_TEX_SIZE * CURSOR_TEX_SIZE * 4) as usize],
                                        cursor_w: 0,
                                        cursor_h: 0,
                                        uploaded_shape_gen: 0,
                                    })
                                } else {
                                    None
                                }
                            } else {
                                None
                            }
                        } else {
                            None
                        }
                    } else {
                        None
                    }
                } else {
                    None
                }
            } else {
                None
            };

            let nv12_desc = D3D11_TEXTURE2D_DESC {
                Width: out_w,
                Height: out_h,
                MipLevels: 1,
                ArraySize: 1,
                Format: DXGI_FORMAT_NV12,
                SampleDesc: DXGI_SAMPLE_DESC {
                    Count: 1,
                    Quality: 0,
                },
                Usage: D3D11_USAGE_DEFAULT,
                BindFlags: D3D11_BIND_RENDER_TARGET.0 as u32,
                CPUAccessFlags: 0,
                MiscFlags: 0,
            };
            let ov_desc = D3D11_VIDEO_PROCESSOR_OUTPUT_VIEW_DESC {
                ViewDimension: D3D11_VPOV_DIMENSION_TEXTURE2D,
                Anonymous: D3D11_VIDEO_PROCESSOR_OUTPUT_VIEW_DESC_0 {
                    Texture2D: D3D11_TEX2D_VPOV { MipSlice: 0 },
                },
            };

            let mut nv12_ring = Vec::with_capacity(NV12_RING_SLOTS);
            for i in 0..NV12_RING_SLOTS {
                let mut tex_opt: Option<ID3D11Texture2D> = None;
                unsafe { device.CreateTexture2D(&nv12_desc, None, Some(&mut tex_opt)) }
                    .map_err(|e| format!("CreateTexture2D nv12[{i}] failed: {e}"))?;
                let texture = tex_opt.ok_or_else(|| format!("nv12[{i}] texture missing"))?;
                let nv12_res: ID3D11Resource = texture
                    .cast()
                    .map_err(|e| format!("nv12[{i}] ID3D11Resource cast failed: {e}"))?;
                let mut ov_opt: Option<ID3D11VideoProcessorOutputView> = None;
                unsafe {
                    video_device.CreateVideoProcessorOutputView(
                        &nv12_res,
                        &enumerator,
                        &ov_desc,
                        Some(&mut ov_opt),
                    )
                }
                .map_err(|e| format!("CreateVideoProcessorOutputView nv12[{i}] failed: {e}"))?;
                let output_view =
                    ov_opt.ok_or_else(|| format!("nv12[{i}] output view missing"))?;
                nv12_ring.push(Nv12RingSlot {
                    texture,
                    output_view,
                    in_use: Arc::new(AtomicBool::new(false)),
                });
            }

            Ok(Self {
                src_w,
                src_h,
                src_fmt,
                out_w,
                out_h,
                video_context,
                video_processor,
                clean_bgra,
                clean_input_view,
                cursor_overlay,
                nv12_ring,
                next_slot: 0,
                has_clean_frame: false,
            })
        }

        fn blit_clean_to_next_nv12(
            &mut self,
            context: &ID3D11DeviceContext,
            cursor: &CursorShapeState,
            cursor_shape_gen: u64,
        ) -> Result<GpuNv12Surface, BlitError> {
            let ring_len = self.nv12_ring.len();
            let mut acquired: Option<(usize, Arc<GpuNv12Lease>)> = None;
            for offset in 0..ring_len {
                let idx = (self.next_slot + offset) % ring_len;
                if let Some(lease) = GpuNv12Lease::acquire(&self.nv12_ring[idx].in_use) {
                    acquired = Some((idx, lease));
                    break;
                }
            }
            let (slot_idx, lease) = acquired.ok_or(BlitError::SlotsBusy)?;
            self.next_slot = (slot_idx + 1) % ring_len;

            let mut cursor_stream_view: Option<ID3D11VideoProcessorInputView> = None;
            if let Some(overlay) = self.cursor_overlay.as_mut() {
                if cursor_shape_gen != overlay.uploaded_shape_gen
                    && cursor.width > 0
                    && !cursor.data.is_empty()
                {
                    let (cw, ch) =
                        rasterize_cursor_to_bgra(cursor, &mut overlay.buf, CURSOR_TEX_SIZE);
                    overlay.cursor_w = cw;
                    overlay.cursor_h = ch;
                    if cw > 0 && ch > 0 {
                        unsafe {
                            context.UpdateSubresource(
                                &overlay.resource,
                                0,
                                None,
                                overlay.buf.as_ptr() as *const core::ffi::c_void,
                                CURSOR_TEX_SIZE * 4,
                                0,
                            );
                        }
                    }
                    overlay.uploaded_shape_gen = cursor_shape_gen;
                }

                if cursor.visible && overlay.cursor_w > 0 && overlay.cursor_h > 0 {
                    let draw_x = cursor.x.saturating_sub(cursor.hotspot_x);
                    let draw_y = cursor.y.saturating_sub(cursor.hotspot_y);
                    let out_w_i = self.out_w as i32;
                    let out_h_i = self.out_h as i32;
                    let dst_left = draw_x.max(0);
                    let dst_top = draw_y.max(0);
                    let dst_right = draw_x.saturating_add(overlay.cursor_w as i32).min(out_w_i);
                    let dst_bottom = draw_y.saturating_add(overlay.cursor_h as i32).min(out_h_i);
                    if dst_right > dst_left && dst_bottom > dst_top {
                        let src_left = dst_left.saturating_sub(draw_x);
                        let src_top = dst_top.saturating_sub(draw_y);
                        let src_right = src_left.saturating_add(dst_right - dst_left);
                        let src_bottom = src_top.saturating_add(dst_bottom - dst_top);
                        let src_rect = RECT {
                            left: src_left,
                            top: src_top,
                            right: src_right,
                            bottom: src_bottom,
                        };
                        let dst_rect = RECT {
                            left: dst_left,
                            top: dst_top,
                            right: dst_right,
                            bottom: dst_bottom,
                        };
                        unsafe {
                            self.video_context.VideoProcessorSetStreamSourceRect(
                                &self.video_processor,
                                1,
                                true,
                                Some(&src_rect),
                            );
                            self.video_context.VideoProcessorSetStreamDestRect(
                                &self.video_processor,
                                1,
                                true,
                                Some(&dst_rect),
                            );
                            self.video_context.VideoProcessorSetStreamAlpha(
                                &self.video_processor,
                                1,
                                true,
                                1.0,
                            );
                        }
                        cursor_stream_view = Some(overlay.input_view.clone());
                    }
                }
            }

            let stream0 = D3D11_VIDEO_PROCESSOR_STREAM {
                Enable: BOOL(1),
                OutputIndex: 0,
                InputFrameOrField: 0,
                PastFrames: 0,
                FutureFrames: 0,
                ppPastSurfaces: core::ptr::null_mut(),
                pInputSurface: core::mem::ManuallyDrop::new(Some(self.clean_input_view.clone())),
                ppFutureSurfaces: core::ptr::null_mut(),
                ppPastSurfacesRight: core::ptr::null_mut(),
                pInputSurfaceRight: core::mem::ManuallyDrop::new(None),
                ppFutureSurfacesRight: core::ptr::null_mut(),
            };

            let blt_res = if let Some(civ) = cursor_stream_view {
                let stream1 = D3D11_VIDEO_PROCESSOR_STREAM {
                    Enable: BOOL(1),
                    OutputIndex: 0,
                    InputFrameOrField: 0,
                    PastFrames: 0,
                    FutureFrames: 0,
                    ppPastSurfaces: core::ptr::null_mut(),
                    pInputSurface: core::mem::ManuallyDrop::new(Some(civ)),
                    ppFutureSurfaces: core::ptr::null_mut(),
                    ppPastSurfacesRight: core::ptr::null_mut(),
                    pInputSurfaceRight: core::mem::ManuallyDrop::new(None),
                    ppFutureSurfacesRight: core::ptr::null_mut(),
                };
                let mut streams = [stream0, stream1];
                let res = unsafe {
                    self.video_context.VideoProcessorBlt(
                        &self.video_processor,
                        &self.nv12_ring[slot_idx].output_view,
                        0,
                        &streams,
                    )
                };
                for s in &mut streams {
                    unsafe {
                        core::mem::ManuallyDrop::drop(&mut s.pInputSurface);
                        core::mem::ManuallyDrop::drop(&mut s.pInputSurfaceRight);
                    }
                }
                res
            } else {
                let mut stream_only = stream0;
                let res = unsafe {
                    self.video_context.VideoProcessorBlt(
                        &self.video_processor,
                        &self.nv12_ring[slot_idx].output_view,
                        0,
                        core::slice::from_ref(&stream_only),
                    )
                };
                unsafe {
                    core::mem::ManuallyDrop::drop(&mut stream_only.pInputSurface);
                    core::mem::ManuallyDrop::drop(&mut stream_only.pInputSurfaceRight);
                }
                res
            };

            blt_res.map_err(|e| BlitError::Fatal(format!("VideoProcessorBlt failed: {e}")))?;

            // Ensure VideoProcessorBlt commands are submitted on the capture context before
            // the NV12 surface is handed across threads to IMFDXGIDeviceManager / MFT.
            unsafe { context.Flush() };

            Ok(GpuNv12Surface {
                texture: self.nv12_ring[slot_idx].texture.clone(),
                width: self.out_w,
                height: self.out_h,
                lease,
            })
        }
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
        cursor_shape_gen: u64,
        cursor_seen_update: bool,
        adapter_name: String,
        adapter_luid: u64,
        gpu_priority_diag: &'static str,
        gpu_converter: Option<GpuZeroCopyConverter>,
        gpu_converter_fail_count: u32,
        gpu_converter_retry_after_ms: u64,
    }

    pub struct DesktopCapturer {
        config: CaptureConfig,
        monitors: Vec<MonitorInfo>,
        active_monitor: MonitorInfo,
        active_window_hwnd: Option<isize>,
        last_cursor: Option<CursorShapeState>,
        backend: CaptureBackendKind,
        dxgi: Option<DxgiDuplicationState>,
        d3d_generation: u64,
        backoff: RecoveryBackoff,
        next_dxgi_retry_ms: u64,
        last_monitor_check_ms: u64,
        idle_tracker: IdleKeepaliveTracker,
        last_secure_active: bool,
        last_secure_check_ms: u64,
        last_real_present_at: Option<Instant>,
        last_mouse_emit_at: Option<Instant>,
        pending_diag: Option<String>,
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
                d3d_generation: 0,
                backoff: RecoveryBackoff::new(),
                next_dxgi_retry_ms: 0,
                last_monitor_check_ms: 0,
                idle_tracker,
                last_secure_active: false,
                last_secure_check_ms: 0,
                last_real_present_at: None,
                last_mouse_emit_at: None,
                pending_diag: None,
            };
            let _ = capturer.try_init_dxgi();
            Ok(capturer)
        }

        pub fn take_diag_message(&mut self) -> Option<String> {
            self.pending_diag.take()
        }

        pub fn reblit_clean_gpu_frame(&mut self, now_ms: u64) -> Option<CapturedFrame> {
            let started = Instant::now();
            let state = self.dxgi.as_mut()?;
            if now_ms < state.gpu_converter_retry_after_ms {
                return None;
            }
            let conv = state.gpu_converter.as_mut()?;
            if !conv.has_clean_frame {
                return None;
            }
            match conv.blit_clean_to_next_nv12(
                &state.context,
                &state.cursor,
                state.cursor_shape_gen,
            ) {
                Ok(gpu_nv12) => {
                    state.gpu_converter_fail_count = 0;
                    state.gpu_converter_retry_after_ms = 0;
                    self.backoff.reset();
                    Some(CapturedFrame {
                        width: gpu_nv12.width,
                        height: gpu_nv12.height,
                        stride: gpu_nv12.width * 4,
                        bgra: Vec::new(),
                        gpu_nv12: Some(gpu_nv12),
                        capture_ms: started.elapsed().as_secs_f32() * 1000.0,
                        captured_at_ms: now_ms,
                        captured_at: started,
                        is_mouse_only: false,
                        monitor_id: self.active_monitor.id.clone(),
                    })
                }
                Err(BlitError::SlotsBusy) => None,
                Err(BlitError::Fatal(reason)) => {
                    state.gpu_converter = None;
                    state.gpu_converter_fail_count = state.gpu_converter_fail_count.saturating_add(1);
                    let backoff_ms = gpu_converter_retry_backoff_ms(state.gpu_converter_fail_count);
                    state.gpu_converter_retry_after_ms = now_ms.saturating_add(backoff_ms);
                    self.pending_diag = Some(format!(
                        "gpu_zero_copy reblit failed (attempt {}, retry in {}ms): {}",
                        state.gpu_converter_fail_count, backoff_ms, reason
                    ));
                    None
                }
            }
        }

        fn clear_dxgi(&mut self) {
            if self.dxgi.take().is_some() {
                self.d3d_generation = self.d3d_generation.saturating_add(1);
            }
            self.last_real_present_at = None;
            self.last_mouse_emit_at = None;
        }

        pub fn shared_d3d11_device(&self) -> Option<SharedD3D11Device> {
            self.dxgi.as_ref().map(|d| SharedD3D11Device {
                device: d.device.clone(),
                adapter_luid: d.adapter_luid,
            })
        }

        pub fn d3d_generation(&self) -> u64 {
            self.d3d_generation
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

        pub fn gpu_priority_diag(&self) -> &'static str {
            self.dxgi
                .as_ref()
                .map(|d| d.gpu_priority_diag)
                .unwrap_or("none")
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
                self.clear_dxgi();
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
            self.clear_dxgi();
            self.next_dxgi_retry_ms = 0;
            self.backend = CaptureBackendKind::WgcFallback;
            let _ = self.try_init_dxgi();
            Ok(picked)
        }

        fn try_init_dxgi(&mut self) -> Result<(), CaptureError> {
            let factory: IDXGIFactory1 = unsafe { CreateDXGIFactory1() }
                .map_err(|e| CaptureError(format!("CreateDXGIFactory1 failed: {e}")))?;

            let target_id = self.active_monitor.id.clone();
            let mut matched: Option<(IDXGIAdapter1, IDXGIOutput, String, u64)> = None;
            let mut fallback_first: Option<(IDXGIAdapter1, IDXGIOutput, String, u64)> = None;

            let mut adapter_idx = 0u32;
            while let Ok(adapter) = unsafe { factory.EnumAdapters1(adapter_idx) } {
                adapter_idx += 1;
                let adapter_desc = unsafe { adapter.GetDesc1() }.ok();
                let adapter_name = adapter_desc
                    .as_ref()
                    .map(|d| utf16_z_to_string(&d.Description))
                    .unwrap_or_else(|| format!("GPU {}", adapter_idx));
                let adapter_luid = adapter_desc
                    .as_ref()
                    .map(|d| {
                        ((d.AdapterLuid.HighPart as u32 as u64) << 32)
                            | (d.AdapterLuid.LowPart as u64)
                    })
                    .unwrap_or(0);

                let mut output_idx = 0u32;
                while let Ok(output) = unsafe { adapter.EnumOutputs(output_idx) } {
                    output_idx += 1;
                    let dev_name = unsafe { output.GetDesc() }
                        .map(|d| utf16_z_to_string(&d.DeviceName))
                        .unwrap_or_default();
                    if fallback_first.is_none() {
                        fallback_first = Some((
                            adapter.clone(),
                            output.clone(),
                            adapter_name.clone(),
                            adapter_luid,
                        ));
                    }
                    if !target_id.is_empty() && dev_name.eq_ignore_ascii_case(&target_id) {
                        matched = Some((
                            adapter.clone(),
                            output.clone(),
                            adapter_name.clone(),
                            adapter_luid,
                        ));
                        break;
                    }
                }
                if matched.is_some() {
                    break;
                }
            }

            let (adapter, output, adapter_name, adapter_luid) = if let Some(m) = matched {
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
            let create_res = unsafe {
                D3D11CreateDevice(
                    &adapter,
                    D3D_DRIVER_TYPE_UNKNOWN,
                    HMODULE::default(),
                    D3D11_CREATE_DEVICE_BGRA_SUPPORT | D3D11_CREATE_DEVICE_VIDEO_SUPPORT,
                    Some(&feature_levels),
                    D3D11_SDK_VERSION,
                    Some(&mut device_opt),
                    None,
                    Some(&mut context_opt),
                )
            };
            if create_res.is_err() {
                device_opt = None;
                context_opt = None;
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
            }

            let device = device_opt.ok_or_else(|| CaptureError("Missing D3D11 device".into()))?;
            let context =
                context_opt.ok_or_else(|| CaptureError("Missing D3D11 context".into()))?;

            if let Ok(mt) = device
                .cast::<ID3D11Multithread>()
                .or_else(|_| context.cast::<ID3D11Multithread>())
            {
                let _ = unsafe { mt.SetMultithreadProtected(true) };
            }
            let gpu_priority_diag = if let Ok(dxgi_dev) = device.cast::<IDXGIDevice>() {
                if unsafe { dxgi_dev.SetGPUThreadPriority(7) }.is_ok() {
                    "7"
                } else if unsafe { dxgi_dev.SetGPUThreadPriority(1) }.is_ok() {
                    "1"
                } else {
                    "denied"
                }
            } else {
                "no_dxgi_dev"
            };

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
                cursor_shape_gen: 0,
                cursor_seen_update: false,
                adapter_name,
                adapter_luid,
                gpu_priority_diag,
                gpu_converter: None,
                gpu_converter_fail_count: 0,
                gpu_converter_retry_after_ms: 0,
            });
            self.d3d_generation = self.d3d_generation.saturating_add(1);
            self.backend = CaptureBackendKind::DxgiDuplication;
            self.backoff.reset();
            self.next_dxgi_retry_ms = 0;
            Ok(())
        }

        pub fn capture_next(&mut self, timeout_ms: u32, now_ms: u64) -> Result<CaptureEvent, CaptureError> {
            self.capture_next_into(timeout_ms, now_ms, None)
        }

        fn maybe_detect_monitor_hotplug(&mut self, now_ms: u64, force: bool) -> Option<Vec<MonitorInfo>> {
            if !force && now_ms.saturating_sub(self.last_monitor_check_ms) < 5000 {
                return None;
            }
            self.last_monitor_check_ms = now_ms;
            let latest = enumerate_monitors();
            if monitor_signature(&latest) != monitor_signature(&self.monitors) {
                self.monitors = latest;
                if self.active_window_hwnd.is_none() {
                    self.active_monitor = pick_monitor(&self.monitors, Some(&self.active_monitor.id));
                    self.clear_dxgi();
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
                self.clear_dxgi();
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
                gpu_nv12: None,
                capture_ms: started.elapsed().as_secs_f32() * 1000.0,
                captured_at_ms: now_ms,
                captured_at: started,
                is_mouse_only: false,
                monitor_id: win_info.id,
            }))
        }

        pub fn capture_next_into(
            &mut self,
            timeout_ms: u32,
            now_ms: u64,
            recycle_buf: Option<Vec<u8>>,
        ) -> Result<CaptureEvent, CaptureError> {
            self.capture_next_into_ex(timeout_ms, now_ms, recycle_buf, false)
        }

        pub fn capture_next_into_ex(
            &mut self,
            timeout_ms: u32,
            now_ms: u64,
            recycle_buf: Option<Vec<u8>>,
            prefer_gpu_zero_copy: bool,
        ) -> Result<CaptureEvent, CaptureError> {
            let need_secure_check = self.last_secure_active
                || self.last_secure_check_ms == 0
                || now_ms.saturating_sub(self.last_secure_check_ms) >= 500;
            if need_secure_check {
                self.last_secure_check_ms = now_ms;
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
                    self.clear_dxgi();
                    self.next_dxgi_retry_ms = 0;
                    return Ok(CaptureEvent::SecureDesktopWarning {
                        active: false,
                        reason: String::new(),
                    });
                }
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
                match self.capture_dxgi_frame(timeout_ms, now_ms, recycle_buf, prefer_gpu_zero_copy) {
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
                        self.clear_dxgi();
                        self.last_secure_check_ms = 0;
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
            prefer_gpu_zero_copy: bool,
        ) -> Result<Option<CapturedFrame>, (u32, Duration, String)> {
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

            let acquired_at = Instant::now();
            let frame_period = Duration::from_micros(1_000_000 / self.config.target_fps.clamp(15, 240) as u64);

            let mouse_updated = frame_info.LastMouseUpdateTime != 0;
            if mouse_updated {
                state.cursor_seen_update = true;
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
                        state.cursor_shape_gen = state.cursor_shape_gen.wrapping_add(1).max(1);
                    }
                }
            }

            // Mouse-only update: re-composite cursor over clean cached frame so pointer moves smoothly.
            if frame_info.LastPresentTime == 0 {
                let _ = unsafe { state.duplication.ReleaseFrame() };
                if !mouse_updated
                    || !should_emit_mouse_only(
                        acquired_at,
                        self.last_real_present_at,
                        self.last_mouse_emit_at,
                        frame_period,
                    )
                {
                    return Ok(None);
                }
                if prefer_gpu_zero_copy && now_ms >= state.gpu_converter_retry_after_ms {
                    if let Some(conv) = state.gpu_converter.as_mut() {
                        if conv.has_clean_frame {
                            match conv.blit_clean_to_next_nv12(
                                &state.context,
                                &state.cursor,
                                state.cursor_shape_gen,
                            ) {
                                Ok(gpu_nv12) => {
                                    state.gpu_converter_fail_count = 0;
                                    state.gpu_converter_retry_after_ms = 0;
                                    self.last_mouse_emit_at = Some(acquired_at);
                                    self.backoff.reset();
                                    return Ok(Some(CapturedFrame {
                                        width: gpu_nv12.width,
                                        height: gpu_nv12.height,
                                        stride: gpu_nv12.width * 4,
                                        bgra: Vec::new(),
                                        gpu_nv12: Some(gpu_nv12),
                                        capture_ms: acquired_at.elapsed().as_secs_f32() * 1000.0,
                                        captured_at_ms: now_ms,
                                        captured_at: acquired_at,
                                        is_mouse_only: true,
                                        monitor_id: self.active_monitor.id.clone(),
                                    }));
                                }
                                Err(BlitError::SlotsBusy) => {
                                    return Ok(None);
                                }
                                Err(BlitError::Fatal(reason)) => {
                                    state.gpu_converter = None;
                                    state.gpu_converter_fail_count = state.gpu_converter_fail_count.saturating_add(1);
                                    let backoff_ms = gpu_converter_retry_backoff_ms(state.gpu_converter_fail_count);
                                    state.gpu_converter_retry_after_ms = now_ms.saturating_add(backoff_ms);
                                    self.pending_diag = Some(format!(
                                        "gpu_zero_copy mouse blit failed (attempt {}, retry in {}ms): {}",
                                        state.gpu_converter_fail_count, backoff_ms, reason
                                    ));
                                }
                            }
                        }
                    }
                }
                if state.clean_w > 0 && state.clean_h > 0 && !state.clean_bgra.is_empty() {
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
                        self.last_mouse_emit_at = Some(acquired_at);
                        self.backoff.reset();
                        return Ok(Some(CapturedFrame {
                            width: w,
                            height: h,
                            stride: row_bytes as u32,
                            bgra,
                            gpu_nv12: None,
                            capture_ms: acquired_at.elapsed().as_secs_f32() * 1000.0,
                            captured_at_ms: now_ms,
                            captured_at: acquired_at,
                            is_mouse_only: true,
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

            if prefer_gpu_zero_copy && now_ms >= state.gpu_converter_retry_after_ms {
                let need_new_conv = match state.gpu_converter.as_ref() {
                    Some(c) => c.src_w != desc.Width || c.src_h != desc.Height || c.src_fmt != desc.Format,
                    None => true,
                };
                if need_new_conv {
                    match GpuZeroCopyConverter::new(
                        &state.device,
                        &state.context,
                        desc.Width,
                        desc.Height,
                        desc.Format,
                        self.config.target_fps,
                    ) {
                        Ok(conv) => {
                            state.gpu_converter = Some(conv);
                        }
                        Err(reason) => {
                            state.gpu_converter = None;
                            state.gpu_converter_fail_count = state.gpu_converter_fail_count.saturating_add(1);
                            let backoff_ms = gpu_converter_retry_backoff_ms(state.gpu_converter_fail_count);
                            state.gpu_converter_retry_after_ms = now_ms.saturating_add(backoff_ms);
                            self.pending_diag = Some(format!(
                                "gpu_zero_copy init failed (fmt={:?}, {}x{}, attempt {}, retry in {}ms): {}",
                                desc.Format, desc.Width, desc.Height, state.gpu_converter_fail_count, backoff_ms, reason
                            ));
                        }
                    }
                }
                if let Some(conv) = state.gpu_converter.as_mut() {
                    unsafe { state.context.CopyResource(&conv.clean_bgra, &texture) };
                    conv.has_clean_frame = true;
                    let _ = unsafe { state.duplication.ReleaseFrame() };

                    match conv.blit_clean_to_next_nv12(
                        &state.context,
                        &state.cursor,
                        state.cursor_shape_gen,
                    ) {
                        Ok(gpu_nv12) => {
                            state.gpu_converter_fail_count = 0;
                            state.gpu_converter_retry_after_ms = 0;
                            if state.cursor.width > 0 && !state.cursor.data.is_empty() {
                                self.last_cursor = Some(state.cursor.clone());
                            }
                            self.last_real_present_at = Some(acquired_at);
                            self.backoff.reset();
                            return Ok(Some(CapturedFrame {
                                width: gpu_nv12.width,
                                height: gpu_nv12.height,
                                stride: gpu_nv12.width * 4,
                                bgra: Vec::new(),
                                gpu_nv12: Some(gpu_nv12),
                                capture_ms: acquired_at.elapsed().as_secs_f32() * 1000.0,
                                captured_at_ms: now_ms,
                                captured_at: acquired_at,
                                is_mouse_only: false,
                                monitor_id: self.active_monitor.id.clone(),
                            }));
                        }
                        Err(BlitError::SlotsBusy) => {
                            return Ok(None);
                        }
                        Err(BlitError::Fatal(reason)) => {
                            state.gpu_converter = None;
                            state.gpu_converter_fail_count = state.gpu_converter_fail_count.saturating_add(1);
                            let backoff_ms = gpu_converter_retry_backoff_ms(state.gpu_converter_fail_count);
                            state.gpu_converter_retry_after_ms = now_ms.saturating_add(backoff_ms);
                            self.pending_diag = Some(format!(
                                "gpu_zero_copy blit failed (fmt={:?}, {}x{}, attempt {}, retry in {}ms): {}",
                                desc.Format, desc.Width, desc.Height, state.gpu_converter_fail_count, backoff_ms, reason
                            ));
                            return Ok(None);
                        }
                    }
                }
            }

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

            self.last_real_present_at = Some(acquired_at);
            self.backoff.reset();
            if cursor_snapshot.is_some() {
                self.last_cursor = cursor_snapshot;
            }
            Ok(Some(CapturedFrame {
                width: desc.Width,
                height: desc.Height,
                stride: row_bytes as u32,
                bgra,
                gpu_nv12: None,
                capture_ms: acquired_at.elapsed().as_secs_f32() * 1000.0,
                captured_at_ms: now_ms,
                captured_at: acquired_at,
                is_mouse_only: false,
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
                gpu_nv12: None,
                capture_ms: started.elapsed().as_secs_f32() * 1000.0,
                captured_at_ms: now_ms,
                captured_at: started,
                is_mouse_only: false,
                monitor_id: mon.id.clone(),
            })
        }
    }
}

#[cfg(not(target_os = "windows"))]
mod win {
    use super::*;

    #[derive(Debug, Clone)]
    pub struct SharedD3D11Device;

    #[derive(Debug, Clone)]
    pub struct GpuNv12Surface;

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

        pub fn gpu_priority_diag(&self) -> &'static str {
            "none"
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

        pub fn shared_d3d11_device(&self) -> Option<SharedD3D11Device> {
            None
        }

        pub fn d3d_generation(&self) -> u64 {
            0
        }

        pub fn take_diag_message(&mut self) -> Option<String> {
            None
        }

        pub fn reblit_clean_gpu_frame(&mut self, _now_ms: u64) -> Option<CapturedFrame> {
            None
        }

        pub fn capture_one_gdi_fallback(&self, now_ms: u64) -> Result<CapturedFrame, CaptureError> {
            let w = self.active_monitor.width.min(64).max(2) & !1;
            let h = self.active_monitor.height.min(64).max(2) & !1;
            Ok(CapturedFrame {
                width: w,
                height: h,
                stride: w * 4,
                bgra: vec![0u8; (w as usize) * (h as usize) * 4],
                gpu_nv12: None,
                capture_ms: 0.1,
                captured_at_ms: now_ms,
                captured_at: Instant::now(),
                is_mouse_only: false,
                monitor_id: self.active_monitor.id.clone(),
            })
        }

        pub fn capture_next(&mut self, timeout_ms: u32, now_ms: u64) -> Result<CaptureEvent, CaptureError> {
            self.capture_next_into(timeout_ms, now_ms, None)
        }

        pub fn capture_next_into(
            &mut self,
            timeout_ms: u32,
            now_ms: u64,
            recycle_buf: Option<Vec<u8>>,
        ) -> Result<CaptureEvent, CaptureError> {
            self.capture_next_into_ex(timeout_ms, now_ms, recycle_buf, false)
        }

        pub fn capture_next_into_ex(
            &mut self,
            _timeout_ms: u32,
            now_ms: u64,
            recycle_buf: Option<Vec<u8>>,
            _prefer_gpu_zero_copy: bool,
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
                gpu_nv12: None,
                capture_ms: 0.1,
                captured_at_ms: now_ms,
                captured_at: Instant::now(),
                is_mouse_only: false,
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
    is_secure_desktop_active, DesktopCapturer, GpuNv12Surface, SharedD3D11Device,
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

    #[test]
    fn map_norm_to_virtual_pixels_handles_multimonitor_negative_offsets_and_edges() {
        let left = MonitorInfo {
            id: "LEFT".into(),
            name: "Left 1080p".into(),
            width: 1920,
            height: 1080,
            x: -1920,
            y: -200,
            dpi_scale: 100,
            is_primary: false,
        };
        assert_eq!(map_norm_to_virtual_pixels(&left, 0, 0), (-1920, -200));
        assert_eq!(
            map_norm_to_virtual_pixels(&left, u16::MAX, u16::MAX),
            (-1, 879)
        );
        let (mx, my) = map_norm_to_virtual_pixels(&left, 32768, 32768);
        assert!((-961..=-959).contains(&mx), "unexpected left midpoint x={mx}");
        assert!((339..=341).contains(&my), "unexpected left midpoint y={my}");

        let primary = MonitorInfo {
            id: "PRIMARY".into(),
            name: "Primary 4K".into(),
            width: 3840,
            height: 2160,
            x: 0,
            y: 0,
            dpi_scale: 150,
            is_primary: true,
        };
        assert_eq!(map_norm_to_virtual_pixels(&primary, 0, 0), (0, 0));
        assert_eq!(
            map_norm_to_virtual_pixels(&primary, u16::MAX, u16::MAX),
            (3839, 2159)
        );

        let right = MonitorInfo {
            id: "RIGHT".into(),
            name: "Right 1440p".into(),
            width: 2560,
            height: 1440,
            x: 3840,
            y: 120,
            dpi_scale: 100,
            is_primary: false,
        };
        assert_eq!(map_norm_to_virtual_pixels(&right, 0, 0), (3840, 120));
        assert_eq!(
            map_norm_to_virtual_pixels(&right, u16::MAX, u16::MAX),
            (6399, 1559)
        );

        let degen = MonitorInfo {
            id: "ZERO".into(),
            name: "Degenerate".into(),
            width: 0,
            height: 0,
            x: -50,
            y: 25,
            dpi_scale: 100,
            is_primary: false,
        };
        assert_eq!(map_norm_to_virtual_pixels(&degen, 0, 0), (-50, 25));
        assert_eq!(
            map_norm_to_virtual_pixels(&degen, u16::MAX, u16::MAX),
            (-50, 25)
        );
    }

    #[test]
    fn map_screen_px_to_synthetic_virtual_px_matches_user_multimonitor_layout() {
        // User host layout: DISPLAY1 at (-1920, 0), DISPLAY6 (Primary) at (0, 0), virtual origin (-1920, 0).
        assert_eq!(map_screen_px_to_synthetic_virtual_px(960, 540, -1920, 0), (2880, 540));
        assert_eq!(map_screen_px_to_synthetic_virtual_px(-960, 540, -1920, 0), (960, 540));
        assert_eq!(map_screen_px_to_synthetic_virtual_px(960, 540, 0, 0), (960, 540));
    }

    #[test]
    fn gpu_nv12_lease_acquires_releases_and_prevents_double_claim() {
        let in_use = Arc::new(AtomicBool::new(false));
        let lease = GpuNv12Lease::acquire(&in_use).expect("first acquire succeeds");
        assert!(GpuNv12Lease::acquire(&in_use).is_none(), "second acquire must fail while held");
        let clone = Arc::clone(&lease);
        drop(lease);
        assert!(GpuNv12Lease::acquire(&in_use).is_none(), "slot must stay locked while clone lives");
        drop(clone);
        let reacquired = GpuNv12Lease::acquire(&in_use);
        assert!(reacquired.is_some(), "slot must release once all Arc clones drop");
    }

    #[test]
    fn gpu_converter_retry_backoff_scales_without_permanent_disable() {
        assert_eq!(gpu_converter_retry_backoff_ms(0), 2_000);
        assert_eq!(gpu_converter_retry_backoff_ms(1), 2_000);
        assert_eq!(gpu_converter_retry_backoff_ms(4), 2_000);
        assert_eq!(gpu_converter_retry_backoff_ms(5), 15_000);
        assert_eq!(gpu_converter_retry_backoff_ms(20), 15_000);
    }

    #[test]
    fn mouse_only_gate_suppresses_during_active_video_and_allows_on_idle() {
        let t0 = Instant::now();
        let period = Duration::from_micros(16_666);

        // No prior frames -> allow cursor update.
        assert!(should_emit_mouse_only(t0, None, None, period));

        // Active video presented 2 ms ago -> suppress mouse-only blit.
        assert!(!should_emit_mouse_only(
            t0 + Duration::from_millis(2),
            Some(t0),
            None,
            period
        ));

        // Idle for full frame period -> allow mouse-only blit.
        let t_idle = t0 + period;
        assert!(should_emit_mouse_only(t_idle, Some(t0), None, period));

        // Rate-limit repeated mouse-only updates within frame_period.
        assert!(!should_emit_mouse_only(
            t_idle + Duration::from_millis(4),
            Some(t0),
            Some(t_idle),
            period
        ));
        assert!(should_emit_mouse_only(
            t_idle + period,
            Some(t0),
            Some(t_idle),
            period
        ));
    }
}
