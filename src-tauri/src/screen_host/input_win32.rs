//! Standalone Rust Win32 input injector (`SendInput`) for `myserver-screen.exe`.
//!
//! 100% isolated from the legacy Python `remote_input_manager.py`.
//! Features:
//! - Absolute Direct Touch mapped onto `MOUSEEVENTF_VIRTUALDESK` (multi-monitor & negative coords)
//! - Relative trackpad motion & mouse wheel / horizontal wheel
//! - Hardware scancode & Unicode text injection (sanitized)
//! - Strict `PermissionMode` enforcement (`ViewOnly` injects zero events)
//! - Deterministic `DeadManWatchdog` (`300 ms`) calling `release_all_inputs()` on disconnect/timeout
//! - UIPI elevation mismatch detection when `SendInput` is silently dropped by Windows.

use super::capture_dxgi::{
    map_norm_to_virtual_desktop, map_norm_to_virtual_pixels,
    map_screen_px_to_synthetic_virtual_px, parse_window_hwnd, VirtualDesktopBounds,
};
use myserver_stream_proto::input::{
    clamp_rel_delta, clamp_scroll_delta, sanitize_unicode_text, DeadManWatchdog, InputEvent,
    MouseButton, TouchAction, DEFAULT_DEAD_MAN_TIMEOUT_MS,
};
use myserver_stream_proto::security::PermissionMode;
use myserver_stream_proto::signaling::MonitorInfo;
use std::collections::{BTreeMap, HashSet};

pub const MAX_TOUCH_CONTACTS: usize = 10;
const TOUCH_CONTACT_RADIUS_PX: i32 = 2;
const TOUCH_DEFAULT_PRESSURE: u32 = 512;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TouchContactPhase {
    Down,
    Update,
    Up,
    Cancel,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct TouchFrameContact {
    pub slot_id: u32,
    pub phase: TouchContactPhase,
    pub px: i32,
    pub py: i32,
    pub pressure: u32,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
struct ActiveTouchContact {
    slot_id: u32,
    px: i32,
    py: i32,
    pressure: u32,
}

pub fn normalize_touch_pressure(raw: u8) -> u32 {
    if raw == 0 {
        TOUCH_DEFAULT_PRESSURE
    } else {
        (((raw as u32) * 1024) / 255).clamp(1, 1024)
    }
}

#[derive(Debug, Clone)]
pub struct InputInjectorConfig {
    pub permission_mode: PermissionMode,
    pub dead_man_timeout_ms: u64,
}

impl Default for InputInjectorConfig {
    fn default() -> Self {
        Self {
            permission_mode: PermissionMode::Control,
            dead_man_timeout_ms: DEFAULT_DEAD_MAN_TIMEOUT_MS,
        }
    }
}

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct InputDispatchOutcome {
    pub injected: usize,
    pub uipi_blocked: bool,
    pub dead_man_triggered: bool,
}

#[derive(Debug, Default, Clone)]
pub struct HeldInputState {
    pub held_mouse_mask: u8,
    pub held_keys: HashSet<(u16, bool)>,
    pub active_touch_count: usize,
}

impl HeldInputState {
    fn mouse_bit(button: MouseButton) -> u8 {
        1u8 << (button as u8)
    }

    pub fn set_mouse(&mut self, button: MouseButton, pressed: bool) {
        let bit = Self::mouse_bit(button);
        if pressed {
            self.held_mouse_mask |= bit;
        } else {
            self.held_mouse_mask &= !bit;
        }
    }

    pub fn set_key(&mut self, scancode: u16, extended: bool, pressed: bool) {
        if pressed {
            self.held_keys.insert((scancode, extended));
        } else {
            self.held_keys.remove(&(scancode, extended));
        }
    }

    pub fn set_active_touch_count(&mut self, count: usize) {
        self.active_touch_count = count;
    }

    pub fn has_any(&self) -> bool {
        self.held_mouse_mask != 0 || !self.held_keys.is_empty() || self.active_touch_count > 0
    }

    pub fn drain_mouse_buttons(&mut self) -> Vec<MouseButton> {
        let mut out = Vec::new();
        for btn in [
            MouseButton::Left,
            MouseButton::Right,
            MouseButton::Middle,
            MouseButton::X1,
            MouseButton::X2,
        ] {
            if (self.held_mouse_mask & Self::mouse_bit(btn)) != 0 {
                out.push(btn);
            }
        }
        self.held_mouse_mask = 0;
        out
    }

    pub fn drain_keys(&mut self) -> Vec<(u16, bool)> {
        let keys: Vec<(u16, bool)> = self.held_keys.iter().copied().collect();
        self.held_keys.clear();
        keys
    }
}

#[cfg(target_os = "windows")]
mod backend {
    use super::*;
    use windows::Win32::Foundation::{CloseHandle, HANDLE, HWND, POINT, RECT};
    use windows::Win32::Security::{
        GetTokenInformation, TokenElevation, TOKEN_ELEVATION, TOKEN_QUERY,
    };
    use windows::Win32::System::Threading::{
        AttachThreadInput, GetCurrentProcess, GetCurrentThreadId, OpenProcess, OpenProcessToken,
        PROCESS_QUERY_LIMITED_INFORMATION,
    };
    use windows::Win32::UI::Controls::{
        CreateSyntheticPointerDevice, DestroySyntheticPointerDevice, HSYNTHETICPOINTERDEVICE,
        POINTER_FEEDBACK_DEFAULT, POINTER_TYPE_INFO, POINTER_TYPE_INFO_0,
    };
    use windows::Win32::UI::Input::KeyboardAndMouse::{
        SendInput, INPUT, INPUT_0, INPUT_KEYBOARD, INPUT_MOUSE, KEYBDINPUT, KEYEVENTF_EXTENDEDKEY,
        KEYEVENTF_KEYUP, KEYEVENTF_SCANCODE, KEYEVENTF_UNICODE, MOUSEEVENTF_ABSOLUTE,
        MOUSEEVENTF_HWHEEL, MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP, MOUSEEVENTF_MIDDLEDOWN,
        MOUSEEVENTF_MIDDLEUP, MOUSEEVENTF_MOVE, MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP,
        MOUSEEVENTF_VIRTUALDESK, MOUSEEVENTF_WHEEL, MOUSEEVENTF_XDOWN, MOUSEEVENTF_XUP,
        MOUSEINPUT, VIRTUAL_KEY,
    };
    use windows::Win32::UI::Input::Pointer::{
        InitializeTouchInjection, InjectSyntheticPointerInput, InjectTouchInput,
        POINTER_FLAG_CANCELED, POINTER_FLAG_DOWN, POINTER_FLAG_INCONTACT, POINTER_FLAG_INRANGE,
        POINTER_FLAG_UP, POINTER_FLAG_UPDATE, POINTER_INFO, POINTER_TOUCH_INFO,
        TOUCH_FEEDBACK_DEFAULT,
    };
    use windows::Win32::UI::WindowsAndMessaging::{
        BringWindowToTop, GetForegroundWindow, GetSystemMetrics, GetWindowThreadProcessId,
        IsIconic, SetForegroundWindow, ShowWindow, PT_TOUCH, SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN,
        SW_RESTORE, TOUCH_FLAG_NONE, TOUCH_MASK_CONTACTAREA, TOUCH_MASK_PRESSURE,
    };

    const XBUTTON1_DATA: u32 = 0x0001;
    const XBUTTON2_DATA: u32 = 0x0002;

    fn send_inputs(batch: &[INPUT]) -> (usize, bool) {
        if batch.is_empty() {
            return (0, false);
        }
        let sent = unsafe { SendInput(batch, core::mem::size_of::<INPUT>() as i32) } as usize;
        let blocked = sent < batch.len() && is_foreground_more_elevated();
        (sent, blocked)
    }

    fn is_process_elevated(process: HANDLE) -> bool {
        let mut token = HANDLE::default();
        if unsafe { OpenProcessToken(process, TOKEN_QUERY, &mut token) }.is_err() {
            return false;
        }
        let mut elev = TOKEN_ELEVATION::default();
        let mut ret_len = 0u32;
        let ok = unsafe {
            GetTokenInformation(
                token,
                TokenElevation,
                Some(&mut elev as *mut _ as *mut core::ffi::c_void),
                core::mem::size_of::<TOKEN_ELEVATION>() as u32,
                &mut ret_len,
            )
        };
        let _ = unsafe { CloseHandle(token) };
        ok.is_ok() && elev.TokenIsElevated != 0
    }

    pub fn is_foreground_more_elevated() -> bool {
        let self_elev = is_process_elevated(unsafe { GetCurrentProcess() });
        if self_elev {
            return false;
        }
        let hwnd = unsafe { GetForegroundWindow() };
        if hwnd.0.is_null() {
            return false;
        }
        let mut pid: u32 = 0;
        unsafe { GetWindowThreadProcessId(hwnd, Some(&mut pid)) };
        if pid == 0 {
            return false;
        }
        let proc_res = unsafe { OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, pid) };
        let Ok(proc_handle) = proc_res else {
            // Access denied opening foreground process strongly implies higher privilege / UIPI.
            return true;
        };
        let fg_elev = is_process_elevated(proc_handle);
        let _ = unsafe { CloseHandle(proc_handle) };
        fg_elev
    }

    fn mouse_input(dx: i32, dy: i32, mouse_data: u32, flags: windows::Win32::UI::Input::KeyboardAndMouse::MOUSE_EVENT_FLAGS) -> INPUT {
        INPUT {
            r#type: INPUT_MOUSE,
            Anonymous: INPUT_0 {
                mi: MOUSEINPUT {
                    dx,
                    dy,
                    mouseData: mouse_data,
                    dwFlags: flags,
                    time: 0,
                    dwExtraInfo: 0,
                },
            },
        }
    }

    fn key_scancode_input(scancode: u16, pressed: bool, extended: bool) -> INPUT {
        let mut flags = KEYEVENTF_SCANCODE;
        if extended {
            flags |= KEYEVENTF_EXTENDEDKEY;
        }
        if !pressed {
            flags |= KEYEVENTF_KEYUP;
        }
        INPUT {
            r#type: INPUT_KEYBOARD,
            Anonymous: INPUT_0 {
                ki: KEYBDINPUT {
                    wVk: VIRTUAL_KEY(0),
                    wScan: scancode,
                    dwFlags: flags,
                    time: 0,
                    dwExtraInfo: 0,
                },
            },
        }
    }

    pub fn inject_move_abs(abs_x: i32, abs_y: i32) -> (usize, bool) {
        let flags = MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK;
        send_inputs(&[mouse_input(abs_x, abs_y, 0, flags)])
    }

    pub fn inject_move_rel(dx: i16, dy: i16) -> (usize, bool) {
        send_inputs(&[mouse_input(dx as i32, dy as i32, 0, MOUSEEVENTF_MOVE)])
    }

    pub fn inject_mouse_button(button: MouseButton, pressed: bool) -> (usize, bool) {
        let (flags, data) = match (button, pressed) {
            (MouseButton::Left, true) => (MOUSEEVENTF_LEFTDOWN, 0),
            (MouseButton::Left, false) => (MOUSEEVENTF_LEFTUP, 0),
            (MouseButton::Right, true) => (MOUSEEVENTF_RIGHTDOWN, 0),
            (MouseButton::Right, false) => (MOUSEEVENTF_RIGHTUP, 0),
            (MouseButton::Middle, true) => (MOUSEEVENTF_MIDDLEDOWN, 0),
            (MouseButton::Middle, false) => (MOUSEEVENTF_MIDDLEUP, 0),
            (MouseButton::X1, true) => (MOUSEEVENTF_XDOWN, XBUTTON1_DATA),
            (MouseButton::X1, false) => (MOUSEEVENTF_XUP, XBUTTON1_DATA),
            (MouseButton::X2, true) => (MOUSEEVENTF_XDOWN, XBUTTON2_DATA),
            (MouseButton::X2, false) => (MOUSEEVENTF_XUP, XBUTTON2_DATA),
        };
        send_inputs(&[mouse_input(0, 0, data, flags)])
    }

    pub fn inject_scroll(dx: i16, dy: i16) -> (usize, bool) {
        let mut batch = Vec::with_capacity(2);
        if dy != 0 {
            batch.push(mouse_input(0, 0, (dy as i32) as u32, MOUSEEVENTF_WHEEL));
        }
        if dx != 0 {
            batch.push(mouse_input(0, 0, (dx as i32) as u32, MOUSEEVENTF_HWHEEL));
        }
        send_inputs(&batch)
    }

    pub fn inject_key_scancode(scancode: u16, pressed: bool, extended: bool) -> (usize, bool) {
        send_inputs(&[key_scancode_input(scancode, pressed, extended)])
    }

    pub fn ensure_window_foreground(hwnd_val: isize) -> bool {
        if hwnd_val == 0 {
            return false;
        }
        let hwnd = HWND(hwnd_val as *mut core::ffi::c_void);
        let fg = unsafe { GetForegroundWindow() };
        if fg == hwnd {
            return true;
        }
        if unsafe { IsIconic(hwnd) }.as_bool() {
            let _ = unsafe { ShowWindow(hwnd, SW_RESTORE) };
        }
        let current_tid = unsafe { GetCurrentThreadId() };
        let fore_tid = if !fg.0.is_null() {
            unsafe { GetWindowThreadProcessId(fg, None) }
        } else {
            0
        };
        let target_tid = unsafe { GetWindowThreadProcessId(hwnd, None) };
        let attached_fore = fore_tid != 0
            && fore_tid != current_tid
            && unsafe { AttachThreadInput(current_tid, fore_tid, true) }.as_bool();
        let attached_target = target_tid != 0
            && target_tid != current_tid
            && target_tid != fore_tid
            && unsafe { AttachThreadInput(current_tid, target_tid, true) }.as_bool();
        let _ = unsafe { BringWindowToTop(hwnd) };
        let ok = unsafe { SetForegroundWindow(hwnd) }.as_bool();
        if attached_target {
            let _ = unsafe { AttachThreadInput(current_tid, target_tid, false) };
        }
        if attached_fore {
            let _ = unsafe { AttachThreadInput(current_tid, fore_tid, false) };
        }
        ok
    }

    pub fn inject_unicode_text(text: &str) -> (usize, bool) {
        let mut batch = Vec::new();
        for unit in text.encode_utf16() {
            batch.push(INPUT {
                r#type: INPUT_KEYBOARD,
                Anonymous: INPUT_0 {
                    ki: KEYBDINPUT {
                        wVk: VIRTUAL_KEY(0),
                        wScan: unit,
                        dwFlags: KEYEVENTF_UNICODE,
                        time: 0,
                        dwExtraInfo: 0,
                    },
                },
            });
            batch.push(INPUT {
                r#type: INPUT_KEYBOARD,
                Anonymous: INPUT_0 {
                    ki: KEYBDINPUT {
                        wVk: VIRTUAL_KEY(0),
                        wScan: unit,
                        dwFlags: KEYEVENTF_UNICODE | KEYEVENTF_KEYUP,
                        time: 0,
                        dwExtraInfo: 0,
                    },
                },
            });
        }
        send_inputs(&batch)
    }

    fn build_pointer_touch_info(
        c: &TouchFrameContact,
        origin_x: i32,
        origin_y: i32,
    ) -> POINTER_TOUCH_INFO {
        let (tx, ty) = map_screen_px_to_synthetic_virtual_px(c.px, c.py, origin_x, origin_y);
        let flags = match c.phase {
            TouchContactPhase::Down => {
                POINTER_FLAG_DOWN | POINTER_FLAG_INRANGE | POINTER_FLAG_INCONTACT
            }
            TouchContactPhase::Update => {
                POINTER_FLAG_UPDATE | POINTER_FLAG_INRANGE | POINTER_FLAG_INCONTACT
            }
            TouchContactPhase::Up => POINTER_FLAG_UP,
            TouchContactPhase::Cancel => POINTER_FLAG_UP | POINTER_FLAG_CANCELED,
        };
        let contact_rect = RECT {
            left: tx.saturating_sub(TOUCH_CONTACT_RADIUS_PX),
            top: ty.saturating_sub(TOUCH_CONTACT_RADIUS_PX),
            right: tx.saturating_add(TOUCH_CONTACT_RADIUS_PX),
            bottom: ty.saturating_add(TOUCH_CONTACT_RADIUS_PX),
        };
        POINTER_TOUCH_INFO {
            pointerInfo: POINTER_INFO {
                pointerType: PT_TOUCH,
                pointerId: c.slot_id,
                pointerFlags: flags,
                ptPixelLocation: POINT { x: tx, y: ty },
                ptPixelLocationRaw: POINT { x: tx, y: ty },
                ..Default::default()
            },
            touchFlags: TOUCH_FLAG_NONE,
            touchMask: TOUCH_MASK_CONTACTAREA | TOUCH_MASK_PRESSURE,
            rcContact: contact_rect,
            rcContactRaw: contact_rect,
            orientation: 0,
            pressure: c.pressure.clamp(1, 1024),
        }
    }

    enum TouchWorkerCmd {
        Inject(
            Vec<TouchFrameContact>,
            std::sync::mpsc::SyncSender<Result<usize, bool>>,
        ),
        Shutdown,
    }

    enum TouchWorkerState {
        Uninitialized,
        Active {
            tx: std::sync::mpsc::SyncSender<TouchWorkerCmd>,
            handle: Option<std::thread::JoinHandle<()>>,
        },
        Unavailable,
    }

    pub struct TouchInjectorBackend {
        state: TouchWorkerState,
    }

    impl TouchInjectorBackend {
        pub fn new() -> Self {
            Self {
                state: TouchWorkerState::Uninitialized,
            }
        }

        pub fn ensure_ready(&mut self) -> bool {
            match self.state {
                TouchWorkerState::Active { .. } => return true,
                TouchWorkerState::Unavailable => return false,
                TouchWorkerState::Uninitialized => {}
            }

            let (cmd_tx, cmd_rx) = std::sync::mpsc::sync_channel::<TouchWorkerCmd>(64);
            let (init_tx, init_rx) = std::sync::mpsc::sync_channel::<bool>(1);
            let spawn_res = std::thread::Builder::new()
                .name("myserver-ss-touch".to_string())
                .spawn(move || {
                    let synth_handle: Option<HSYNTHETICPOINTERDEVICE> = unsafe {
                        CreateSyntheticPointerDevice(
                            PT_TOUCH,
                            MAX_TOUCH_CONTACTS as u32,
                            POINTER_FEEDBACK_DEFAULT,
                        )
                    }
                    .ok()
                    .filter(|h| !h.is_invalid());

                    let use_legacy = if synth_handle.is_none() {
                        unsafe {
                            InitializeTouchInjection(
                                MAX_TOUCH_CONTACTS as u32,
                                TOUCH_FEEDBACK_DEFAULT,
                            )
                        }
                        .is_ok()
                    } else {
                        false
                    };

                    if synth_handle.is_none() && !use_legacy {
                        let _ = init_tx.send(false);
                        return;
                    }
                    let _ = init_tx.send(true);

                    while let Ok(cmd) = cmd_rx.recv() {
                        match cmd {
                            TouchWorkerCmd::Inject(contacts, reply_tx) => {
                                let res = if let Some(handle) = synth_handle {
                                    let v_left = unsafe { GetSystemMetrics(SM_XVIRTUALSCREEN) };
                                    let v_top = unsafe { GetSystemMetrics(SM_YVIRTUALSCREEN) };
                                    let batch: Vec<POINTER_TYPE_INFO> = contacts
                                        .iter()
                                        .map(|c| POINTER_TYPE_INFO {
                                            r#type: PT_TOUCH,
                                            Anonymous: POINTER_TYPE_INFO_0 {
                                                touchInfo: build_pointer_touch_info(c, v_left, v_top),
                                            },
                                        })
                                        .collect();
                                    unsafe { InjectSyntheticPointerInput(handle, &batch) }
                                } else {
                                    let batch: Vec<POINTER_TOUCH_INFO> = contacts
                                        .iter()
                                        .map(|c| build_pointer_touch_info(c, 0, 0))
                                        .collect();
                                    unsafe { InjectTouchInput(&batch) }
                                };
                                match res {
                                    Ok(()) => {
                                        let _ = reply_tx.send(Ok(contacts.len()));
                                    }
                                    Err(_) => {
                                        let _ = reply_tx.send(Err(is_foreground_more_elevated()));
                                    }
                                }
                            }
                            TouchWorkerCmd::Shutdown => break,
                        }
                    }

                    if let Some(handle) = synth_handle {
                        if !handle.is_invalid() {
                            unsafe { DestroySyntheticPointerDevice(handle) };
                        }
                    }
                });

            let Ok(handle) = spawn_res else {
                self.state = TouchWorkerState::Unavailable;
                return false;
            };
            let ok = init_rx.recv().unwrap_or(false);
            if ok {
                self.state = TouchWorkerState::Active {
                    tx: cmd_tx,
                    handle: Some(handle),
                };
                true
            } else {
                let _ = handle.join();
                self.state = TouchWorkerState::Unavailable;
                false
            }
        }

        pub fn is_available(&self) -> bool {
            !matches!(self.state, TouchWorkerState::Unavailable)
        }

        pub fn inject_frame(&mut self, contacts: &[TouchFrameContact]) -> (usize, bool) {
            if contacts.is_empty() {
                return (0, false);
            }
            if !self.ensure_ready() {
                return (0, false);
            }
            let (reply_tx, reply_rx) = std::sync::mpsc::sync_channel(1);
            let send_ok = match &self.state {
                TouchWorkerState::Active { tx, .. } => {
                    tx.send(TouchWorkerCmd::Inject(contacts.to_vec(), reply_tx))
                        .is_ok()
                }
                _ => false,
            };
            if !send_ok {
                self.state = TouchWorkerState::Unavailable;
                return (0, false);
            }
            match reply_rx.recv() {
                Ok(Ok(n)) => (n, false),
                Ok(Err(uipi)) => (0, uipi),
                Err(_) => {
                    self.state = TouchWorkerState::Unavailable;
                    (0, false)
                }
            }
        }
    }

    impl Drop for TouchInjectorBackend {
        fn drop(&mut self) {
            if let TouchWorkerState::Active { tx, mut handle } =
                core::mem::replace(&mut self.state, TouchWorkerState::Unavailable)
            {
                let _ = tx.send(TouchWorkerCmd::Shutdown);
                drop(tx);
                if let Some(h) = handle.take() {
                    let _ = h.join();
                }
            }
        }
    }
}

#[cfg(not(target_os = "windows"))]
mod backend {
    use super::*;

    pub fn inject_move_abs(_abs_x: i32, _abs_y: i32) -> (usize, bool) {
        (1, false)
    }

    pub fn inject_move_rel(_dx: i16, _dy: i16) -> (usize, bool) {
        (1, false)
    }

    pub fn inject_mouse_button(_button: MouseButton, _pressed: bool) -> (usize, bool) {
        (1, false)
    }

    pub fn inject_scroll(dx: i16, dy: i16) -> (usize, bool) {
        let count = usize::from(dx != 0) + usize::from(dy != 0);
        (count, false)
    }

    pub fn inject_key_scancode(_scancode: u16, _pressed: bool, _extended: bool) -> (usize, bool) {
        (1, false)
    }

    pub fn ensure_window_foreground(_hwnd_val: isize) -> bool {
        true
    }

    pub fn inject_unicode_text(text: &str) -> (usize, bool) {
        (text.encode_utf16().count() * 2, false)
    }

    pub struct TouchInjectorBackend {
        available: bool,
        recorded_frames: Vec<Vec<TouchFrameContact>>,
    }

    impl TouchInjectorBackend {
        pub fn new() -> Self {
            Self {
                available: true,
                recorded_frames: Vec::new(),
            }
        }

        pub fn ensure_ready(&mut self) -> bool {
            self.available
        }

        pub fn is_available(&self) -> bool {
            self.available
        }

        pub fn inject_frame(&mut self, contacts: &[TouchFrameContact]) -> (usize, bool) {
            if !self.available || contacts.is_empty() {
                return (0, false);
            }
            self.recorded_frames.push(contacts.to_vec());
            (contacts.len(), false)
        }

        #[cfg(test)]
        pub fn set_available(&mut self, available: bool) {
            self.available = available;
        }

        #[cfg(test)]
        pub fn recorded_frames(&self) -> &[Vec<TouchFrameContact>] {
            &self.recorded_frames
        }
    }
}

pub struct Win32InputInjector {
    config: InputInjectorConfig,
    active_monitor: MonitorInfo,
    virtual_bounds: VirtualDesktopBounds,
    held: HeldInputState,
    watchdog: DeadManWatchdog,
    last_touch_down: bool,
    active_touches: BTreeMap<u8, ActiveTouchContact>,
    touch_backend: backend::TouchInjectorBackend,
    target_window_hwnd: Option<isize>,
    last_focus_attempt_ms: u64,
}

impl Win32InputInjector {
    pub fn new(
        config: InputInjectorConfig,
        active_monitor: MonitorInfo,
        virtual_bounds: VirtualDesktopBounds,
    ) -> Self {
        let watchdog = DeadManWatchdog::new(config.dead_man_timeout_ms);
        let target_window_hwnd = parse_window_hwnd(&active_monitor.id);
        Self {
            config,
            active_monitor,
            virtual_bounds,
            held: HeldInputState::default(),
            watchdog,
            last_touch_down: false,
            active_touches: BTreeMap::new(),
            touch_backend: backend::TouchInjectorBackend::new(),
            target_window_hwnd,
            last_focus_attempt_ms: 0,
        }
    }

    fn allocate_touch_slot(&self) -> Option<u32> {
        for slot in 0..(MAX_TOUCH_CONTACTS as u32) {
            if !self.active_touches.values().any(|c| c.slot_id == slot) {
                return Some(slot);
            }
        }
        None
    }

    fn release_all_touches(&mut self) -> usize {
        if self.active_touches.is_empty() {
            self.held.set_active_touch_count(0);
            return 0;
        }
        let cancel_frame: Vec<TouchFrameContact> = self
            .active_touches
            .values()
            .map(|c| TouchFrameContact {
                slot_id: c.slot_id,
                phase: TouchContactPhase::Cancel,
                px: c.px,
                py: c.py,
                pressure: c.pressure,
            })
            .collect();
        self.active_touches.clear();
        self.held.set_active_touch_count(0);
        let (n, _) = self.touch_backend.inject_frame(&cancel_frame);
        n
    }

    pub fn set_permission_mode(&mut self, mode: PermissionMode, now_ms: u64) {
        if self.config.permission_mode != mode && mode == PermissionMode::ViewOnly {
            self.release_all_inputs(now_ms);
        }
        self.config.permission_mode = mode;
    }

    pub fn update_display_geometry(
        &mut self,
        active_monitor: MonitorInfo,
        virtual_bounds: VirtualDesktopBounds,
    ) {
        if self.active_monitor.id != active_monitor.id && !self.active_touches.is_empty() {
            self.release_all_touches();
        }
        let next_hwnd = parse_window_hwnd(&active_monitor.id);
        let switched_window = next_hwnd.is_some() && next_hwnd != self.target_window_hwnd;
        self.target_window_hwnd = next_hwnd;
        self.active_monitor = active_monitor;
        self.virtual_bounds = virtual_bounds;
        if switched_window {
            self.last_focus_attempt_ms = 0;
            if let Some(hwnd) = next_hwnd {
                let _ = backend::ensure_window_foreground(hwnd);
            }
        }
    }

    fn maybe_focus_target_window(&mut self, now_ms: u64) {
        if let Some(hwnd) = self.target_window_hwnd {
            if self.last_focus_attempt_ms == 0
                || now_ms.saturating_sub(self.last_focus_attempt_ms) >= 300
            {
                self.last_focus_attempt_ms = now_ms;
                let _ = backend::ensure_window_foreground(hwnd);
            }
        }
    }

    pub fn held_state(&self) -> &HeldInputState {
        &self.held
    }

    pub fn dispatch(&mut self, event: InputEvent, now_ms: u64) -> InputDispatchOutcome {
        if self.config.permission_mode != PermissionMode::Control {
            return InputDispatchOutcome::default();
        }

        let mut outcome = InputDispatchOutcome::default();
        match event {
            InputEvent::MoveRel { dx, dy } => {
                let (n, blocked) = backend::inject_move_rel(
                    clamp_rel_delta(dx as i32),
                    clamp_rel_delta(dy as i32),
                );
                outcome.injected = n;
                outcome.uipi_blocked = blocked;
                self.watchdog.on_input(now_ms, self.held.has_any());
            }
            InputEvent::MoveAbs { x_norm, y_norm } => {
                let (abs_x, abs_y) = map_norm_to_virtual_desktop(
                    &self.active_monitor,
                    &self.virtual_bounds,
                    x_norm,
                    y_norm,
                );
                let (n, blocked) = backend::inject_move_abs(abs_x, abs_y);
                outcome.injected = n;
                outcome.uipi_blocked = blocked;
                self.watchdog.on_input(now_ms, self.held.has_any());
            }
            InputEvent::MouseBtn { button, pressed } => {
                if pressed {
                    self.maybe_focus_target_window(now_ms);
                }
                self.held.set_mouse(button, pressed);
                let (n, blocked) = backend::inject_mouse_button(button, pressed);
                outcome.injected = n;
                outcome.uipi_blocked = blocked;
                self.watchdog.on_input(now_ms, self.held.has_any());
            }
            InputEvent::Scroll { dx, dy } => {
                let (n, blocked) = backend::inject_scroll(
                    clamp_scroll_delta(dx as i32),
                    clamp_scroll_delta(dy as i32),
                );
                outcome.injected = n;
                outcome.uipi_blocked = blocked;
                self.watchdog.on_input(now_ms, self.held.has_any());
            }
            InputEvent::KeyScancode {
                scancode,
                pressed,
                extended,
            } => {
                if pressed {
                    self.maybe_focus_target_window(now_ms);
                }
                self.held.set_key(scancode, extended, pressed);
                let (n, blocked) = backend::inject_key_scancode(scancode, pressed, extended);
                outcome.injected = n;
                outcome.uipi_blocked = blocked;
                self.watchdog.on_input(now_ms, self.held.has_any());
            }
            InputEvent::UnicodeText { text } => {
                let clean = sanitize_unicode_text(&text);
                if !clean.is_empty() {
                    self.maybe_focus_target_window(now_ms);
                    let (n, blocked) = backend::inject_unicode_text(&clean);
                    outcome.injected = n;
                    outcome.uipi_blocked = blocked;
                }
                self.watchdog.on_input(now_ms, self.held.has_any());
            }
            InputEvent::TouchPoint {
                pointer_id,
                action,
                x_norm,
                y_norm,
                pressure,
            } => {
                if matches!(action, TouchAction::Down)
                    && self.active_touches.is_empty()
                    && !self.last_touch_down
                {
                    self.maybe_focus_target_window(now_ms);
                }
                if self.touch_backend.ensure_ready() {
                    let (px, py) =
                        map_norm_to_virtual_pixels(&self.active_monitor, x_norm, y_norm);
                    let norm_pressure = normalize_touch_pressure(pressure);
                    let mut frame: Vec<TouchFrameContact> =
                        Vec::with_capacity(self.active_touches.len() + 1);
                    match action {
                        TouchAction::Down => {
                            if let Some(existing) = self.active_touches.get_mut(&pointer_id) {
                                existing.px = px;
                                existing.py = py;
                                existing.pressure = norm_pressure;
                                for c in self.active_touches.values() {
                                    frame.push(TouchFrameContact {
                                        slot_id: c.slot_id,
                                        phase: TouchContactPhase::Update,
                                        px: c.px,
                                        py: c.py,
                                        pressure: c.pressure,
                                    });
                                }
                            } else if let Some(slot_id) = self.allocate_touch_slot() {
                                self.active_touches.insert(
                                    pointer_id,
                                    ActiveTouchContact {
                                        slot_id,
                                        px,
                                        py,
                                        pressure: norm_pressure,
                                    },
                                );
                                for (&pid, c) in &self.active_touches {
                                    frame.push(TouchFrameContact {
                                        slot_id: c.slot_id,
                                        phase: if pid == pointer_id {
                                            TouchContactPhase::Down
                                        } else {
                                            TouchContactPhase::Update
                                        },
                                        px: c.px,
                                        py: c.py,
                                        pressure: c.pressure,
                                    });
                                }
                            }
                        }
                        TouchAction::Move => {
                            if let Some(existing) = self.active_touches.get_mut(&pointer_id) {
                                existing.px = px;
                                existing.py = py;
                                existing.pressure = norm_pressure;
                                for c in self.active_touches.values() {
                                    frame.push(TouchFrameContact {
                                        slot_id: c.slot_id,
                                        phase: TouchContactPhase::Update,
                                        px: c.px,
                                        py: c.py,
                                        pressure: c.pressure,
                                    });
                                }
                            }
                        }
                        TouchAction::Up => {
                            if let Some(mut target) = self.active_touches.remove(&pointer_id) {
                                target.px = px;
                                target.py = py;
                                target.pressure = norm_pressure;
                                for c in self.active_touches.values() {
                                    frame.push(TouchFrameContact {
                                        slot_id: c.slot_id,
                                        phase: TouchContactPhase::Update,
                                        px: c.px,
                                        py: c.py,
                                        pressure: c.pressure,
                                    });
                                }
                                frame.push(TouchFrameContact {
                                    slot_id: target.slot_id,
                                    phase: TouchContactPhase::Up,
                                    px: target.px,
                                    py: target.py,
                                    pressure: target.pressure,
                                });
                            }
                        }
                        TouchAction::Cancel => {
                            if let Some(mut target) = self.active_touches.remove(&pointer_id) {
                                target.px = px;
                                target.py = py;
                                target.pressure = norm_pressure;
                                for c in self.active_touches.values() {
                                    frame.push(TouchFrameContact {
                                        slot_id: c.slot_id,
                                        phase: TouchContactPhase::Update,
                                        px: c.px,
                                        py: c.py,
                                        pressure: c.pressure,
                                    });
                                }
                                frame.push(TouchFrameContact {
                                    slot_id: target.slot_id,
                                    phase: TouchContactPhase::Cancel,
                                    px: target.px,
                                    py: target.py,
                                    pressure: target.pressure,
                                });
                            }
                        }
                    }
                    if !frame.is_empty() {
                        let (n, blocked) = self.touch_backend.inject_frame(&frame);
                        outcome.injected += n;
                        outcome.uipi_blocked |= blocked;
                    }
                    self.held.set_active_touch_count(self.active_touches.len());
                    self.watchdog.on_input(now_ms, self.held.has_any());
                } else if pointer_id == 0 {
                    let (abs_x, abs_y) = map_norm_to_virtual_desktop(
                        &self.active_monitor,
                        &self.virtual_bounds,
                        x_norm,
                        y_norm,
                    );
                    let (n1, b1) = backend::inject_move_abs(abs_x, abs_y);
                    outcome.injected += n1;
                    outcome.uipi_blocked |= b1;
                    match action {
                        TouchAction::Down => {
                            if !self.last_touch_down {
                                self.last_touch_down = true;
                                self.held.set_mouse(MouseButton::Left, true);
                                let (n2, b2) =
                                    backend::inject_mouse_button(MouseButton::Left, true);
                                outcome.injected += n2;
                                outcome.uipi_blocked |= b2;
                            }
                        }
                        TouchAction::Up | TouchAction::Cancel => {
                            if self.last_touch_down {
                                self.last_touch_down = false;
                                self.held.set_mouse(MouseButton::Left, false);
                                let (n2, b2) =
                                    backend::inject_mouse_button(MouseButton::Left, false);
                                outcome.injected += n2;
                                outcome.uipi_blocked |= b2;
                            }
                        }
                        TouchAction::Move => {}
                    }
                    self.watchdog.on_input(now_ms, self.held.has_any());
                }
            }
            InputEvent::InputHeartbeat => {
                self.watchdog.on_heartbeat(now_ms);
                if !self.active_touches.is_empty() && self.touch_backend.is_available() {
                    let refresh: Vec<TouchFrameContact> = self
                        .active_touches
                        .values()
                        .map(|c| TouchFrameContact {
                            slot_id: c.slot_id,
                            phase: TouchContactPhase::Update,
                            px: c.px,
                            py: c.py,
                            pressure: c.pressure,
                        })
                        .collect();
                    let (n, blocked) = self.touch_backend.inject_frame(&refresh);
                    outcome.injected = n;
                    outcome.uipi_blocked = blocked;
                }
            }
            InputEvent::ReleaseAll => {
                outcome.injected = self.release_all_inputs(now_ms);
            }
            InputEvent::AndroidNav { .. } | InputEvent::GamepadState { .. } => {
                // Virtual gamepad arrives in Fase 5; AndroidNav applies to Android Host only.
            }
        }
        outcome
    }

    pub fn poll_dead_man(&mut self, now_ms: u64) -> bool {
        if self.watchdog.check_expired(now_ms) {
            self.release_all_inputs(now_ms);
            return true;
        }
        false
    }

    pub fn release_all_inputs(&mut self, now_ms: u64) -> usize {
        let mut released = 0usize;
        for btn in self.held.drain_mouse_buttons() {
            let (n, _) = backend::inject_mouse_button(btn, false);
            released += n;
        }
        for (scancode, extended) in self.held.drain_keys() {
            let (n, _) = backend::inject_key_scancode(scancode, false, extended);
            released += n;
        }
        released += self.release_all_touches();
        self.last_touch_down = false;
        self.watchdog.reset(now_ms);
        released
    }
}

impl Drop for Win32InputInjector {
    fn drop(&mut self) {
        if self.held.has_any() || !self.active_touches.is_empty() {
            self.release_all_inputs(0);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn test_monitor() -> MonitorInfo {
        MonitorInfo {
            id: "MON1".into(),
            name: "Primary".into(),
            width: 1920,
            height: 1080,
            x: 0,
            y: 0,
            dpi_scale: 100,
            is_primary: true,
        }
    }

    #[test]
    fn view_only_mode_blocks_all_input_injection() {
        let mon = test_monitor();
        let bounds = VirtualDesktopBounds::default();
        let mut inj = Win32InputInjector::new(
            InputInjectorConfig {
                permission_mode: PermissionMode::ViewOnly,
                dead_man_timeout_ms: 300,
            },
            mon,
            bounds,
        );
        let out = inj.dispatch(
            InputEvent::MouseBtn {
                button: MouseButton::Left,
                pressed: true,
            },
            100,
        );
        assert_eq!(out.injected, 0);
        assert!(!inj.held_state().has_any());
    }

    #[test]
    fn dead_man_switch_releases_stuck_keys_and_mouse_after_300ms() {
        let mon = test_monitor();
        let bounds = VirtualDesktopBounds::default();
        let mut inj = Win32InputInjector::new(InputInjectorConfig::default(), mon, bounds);
        inj.dispatch(
            InputEvent::KeyScancode {
                scancode: 0x11,
                pressed: true,
                extended: false,
            },
            1000,
        );
        inj.dispatch(
            InputEvent::MouseBtn {
                button: MouseButton::Left,
                pressed: true,
            },
            1010,
        );
        assert!(inj.held_state().has_any());
        assert!(!inj.poll_dead_man(1250));
        assert!(inj.poll_dead_man(1310));
        assert!(!inj.held_state().has_any());
    }

    #[test]
    fn heartbeat_keeps_held_input_alive() {
        let mon = test_monitor();
        let bounds = VirtualDesktopBounds::default();
        let mut inj = Win32InputInjector::new(InputInjectorConfig::default(), mon, bounds);
        inj.dispatch(
            InputEvent::KeyScancode {
                scancode: 0x1E,
                pressed: true,
                extended: false,
            },
            1000,
        );
        inj.dispatch(InputEvent::InputHeartbeat, 1200);
        assert!(!inj.poll_dead_man(1400));
        assert!(inj.poll_dead_man(1505));
    }

    #[test]
    fn window_source_updates_target_hwnd_and_clears_for_display() {
        let mut mon = test_monitor();
        let bounds = VirtualDesktopBounds::default();
        let mut inj = Win32InputInjector::new(InputInjectorConfig::default(), mon.clone(), bounds);
        assert_eq!(inj.target_window_hwnd, None);

        mon.id = "win:0x12AB34".into();
        inj.update_display_geometry(mon.clone(), bounds);
        assert_eq!(inj.target_window_hwnd, Some(0x12AB34));

        mon.id = "PRIMARY".into();
        inj.update_display_geometry(mon, bounds);
        assert_eq!(inj.target_window_hwnd, None);
    }

    #[cfg(not(target_os = "windows"))]
    #[test]
    fn native_touch_single_finger_lifecycle_and_negative_monitor_pixels() {
        let mut mon = test_monitor();
        mon.x = -1920;
        mon.y = -200;
        let bounds = VirtualDesktopBounds::default();
        let mut inj = Win32InputInjector::new(InputInjectorConfig::default(), mon, bounds);

        inj.dispatch(
            InputEvent::TouchPoint {
                pointer_id: 0,
                action: TouchAction::Down,
                x_norm: 0,
                y_norm: 0,
                pressure: 0,
            },
            100,
        );
        inj.dispatch(
            InputEvent::TouchPoint {
                pointer_id: 0,
                action: TouchAction::Move,
                x_norm: u16::MAX,
                y_norm: u16::MAX,
                pressure: 255,
            },
            116,
        );
        inj.dispatch(
            InputEvent::TouchPoint {
                pointer_id: 0,
                action: TouchAction::Up,
                x_norm: u16::MAX,
                y_norm: u16::MAX,
                pressure: 128,
            },
            132,
        );

        let frames = inj.touch_backend.recorded_frames();
        assert_eq!(frames.len(), 3);
        assert_eq!(frames[0][0].phase, TouchContactPhase::Down);
        assert_eq!((frames[0][0].px, frames[0][0].py), (-1920, -200));
        assert_eq!(frames[0][0].pressure, TOUCH_DEFAULT_PRESSURE);
        assert_eq!(frames[1][0].phase, TouchContactPhase::Update);
        assert_eq!((frames[1][0].px, frames[1][0].py), (-1, 879));
        assert_eq!(frames[1][0].pressure, 1024);
        assert_eq!(frames[2][0].phase, TouchContactPhase::Up);
        assert!(!inj.held_state().has_any());
    }

    #[cfg(not(target_os = "windows"))]
    #[test]
    fn native_touch_multitouch_includes_all_active_contacts_and_compacts_slots() {
        let mon = test_monitor();
        let bounds = VirtualDesktopBounds::default();
        let mut inj = Win32InputInjector::new(InputInjectorConfig::default(), mon, bounds);

        inj.dispatch(
            InputEvent::TouchPoint {
                pointer_id: 1,
                action: TouchAction::Down,
                x_norm: 1000,
                y_norm: 1000,
                pressure: 120,
            },
            100,
        );
        // Duplicate Down for pointer 1 becomes Update instead of leaking a second slot.
        inj.dispatch(
            InputEvent::TouchPoint {
                pointer_id: 1,
                action: TouchAction::Down,
                x_norm: 1200,
                y_norm: 1200,
                pressure: 120,
            },
            110,
        );
        inj.dispatch(
            InputEvent::TouchPoint {
                pointer_id: 2,
                action: TouchAction::Down,
                x_norm: 40000,
                y_norm: 20000,
                pressure: 120,
            },
            120,
        );
        inj.dispatch(
            InputEvent::TouchPoint {
                pointer_id: 1,
                action: TouchAction::Up,
                x_norm: 1500,
                y_norm: 1500,
                pressure: 120,
            },
            140,
        );
        // New pointer 3 reuses freed slot 0.
        inj.dispatch(
            InputEvent::TouchPoint {
                pointer_id: 3,
                action: TouchAction::Down,
                x_norm: 30000,
                y_norm: 30000,
                pressure: 120,
            },
            160,
        );

        let frames = inj.touch_backend.recorded_frames();
        assert_eq!(frames.len(), 5);
        assert_eq!(frames[1].len(), 1);
        assert_eq!(frames[1][0].phase, TouchContactPhase::Update);
        assert_eq!(frames[2].len(), 2);
        assert!(frames[2].iter().any(|c| c.slot_id == 0 && c.phase == TouchContactPhase::Update));
        assert!(frames[2].iter().any(|c| c.slot_id == 1 && c.phase == TouchContactPhase::Down));
        assert_eq!(frames[3].len(), 2);
        assert!(frames[3].iter().any(|c| c.slot_id == 1 && c.phase == TouchContactPhase::Update));
        assert!(frames[3].iter().any(|c| c.slot_id == 0 && c.phase == TouchContactPhase::Up));
        assert!(frames[4].iter().any(|c| c.slot_id == 0 && c.phase == TouchContactPhase::Down));
    }

    #[cfg(not(target_os = "windows"))]
    #[test]
    fn native_touch_enforces_max_10_contacts_and_ignores_orphan_move_or_up() {
        let mon = test_monitor();
        let bounds = VirtualDesktopBounds::default();
        let mut inj = Win32InputInjector::new(InputInjectorConfig::default(), mon, bounds);

        inj.dispatch(
            InputEvent::TouchPoint {
                pointer_id: 9,
                action: TouchAction::Move,
                x_norm: 5000,
                y_norm: 5000,
                pressure: 100,
            },
            100,
        );
        inj.dispatch(
            InputEvent::TouchPoint {
                pointer_id: 9,
                action: TouchAction::Up,
                x_norm: 5000,
                y_norm: 5000,
                pressure: 100,
            },
            110,
        );
        assert!(inj.touch_backend.recorded_frames().is_empty());

        for pid in 0u8..12u8 {
            inj.dispatch(
                InputEvent::TouchPoint {
                    pointer_id: pid,
                    action: TouchAction::Down,
                    x_norm: (pid as u16) * 1000,
                    y_norm: 5000,
                    pressure: 100,
                },
                200 + pid as u64,
            );
        }
        assert_eq!(inj.active_touches.len(), MAX_TOUCH_CONTACTS);
        assert_eq!(inj.touch_backend.recorded_frames().len(), MAX_TOUCH_CONTACTS);
    }

    #[cfg(not(target_os = "windows"))]
    #[test]
    fn native_touch_heartbeat_refreshes_stationary_contacts_and_dead_man_cancels_all() {
        let mon = test_monitor();
        let bounds = VirtualDesktopBounds::default();
        let mut inj = Win32InputInjector::new(InputInjectorConfig::default(), mon, bounds);

        inj.dispatch(
            InputEvent::TouchPoint {
                pointer_id: 0,
                action: TouchAction::Down,
                x_norm: 10000,
                y_norm: 10000,
                pressure: 128,
            },
            1000,
        );
        inj.dispatch(InputEvent::InputHeartbeat, 1200);
        assert!(!inj.poll_dead_man(1400));
        assert!(inj.poll_dead_man(1505));
        assert!(!inj.held_state().has_any());

        let frames = inj.touch_backend.recorded_frames();
        assert_eq!(frames.len(), 3);
        assert_eq!(frames[1][0].phase, TouchContactPhase::Update);
        assert_eq!(frames[2][0].phase, TouchContactPhase::Cancel);
    }

    #[cfg(not(target_os = "windows"))]
    #[test]
    fn native_touch_view_only_blocks_and_monitor_switch_cancels_stale_contacts() {
        let mut mon = test_monitor();
        let bounds = VirtualDesktopBounds::default();
        let mut vo_inj = Win32InputInjector::new(
            InputInjectorConfig {
                permission_mode: PermissionMode::ViewOnly,
                dead_man_timeout_ms: 300,
            },
            mon.clone(),
            bounds,
        );
        let vo_out = vo_inj.dispatch(
            InputEvent::TouchPoint {
                pointer_id: 0,
                action: TouchAction::Down,
                x_norm: 1000,
                y_norm: 1000,
                pressure: 100,
            },
            100,
        );
        assert_eq!(vo_out.injected, 0);
        assert!(vo_inj.touch_backend.recorded_frames().is_empty());

        let mut inj = Win32InputInjector::new(InputInjectorConfig::default(), mon.clone(), bounds);
        inj.dispatch(
            InputEvent::TouchPoint {
                pointer_id: 0,
                action: TouchAction::Down,
                x_norm: 1000,
                y_norm: 1000,
                pressure: 100,
            },
            100,
        );
        mon.id = "MON2".into();
        inj.update_display_geometry(mon, bounds);
        assert!(!inj.held_state().has_any());
        let frames = inj.touch_backend.recorded_frames();
        assert_eq!(frames.len(), 2);
        assert_eq!(frames[1][0].phase, TouchContactPhase::Cancel);
    }

    #[cfg(not(target_os = "windows"))]
    #[test]
    fn native_touch_falls_back_to_mouse_when_backend_unavailable() {
        let mon = test_monitor();
        let bounds = VirtualDesktopBounds::default();
        let mut inj = Win32InputInjector::new(InputInjectorConfig::default(), mon, bounds);
        inj.touch_backend.set_available(false);

        let out_down = inj.dispatch(
            InputEvent::TouchPoint {
                pointer_id: 0,
                action: TouchAction::Down,
                x_norm: 5000,
                y_norm: 5000,
                pressure: 100,
            },
            100,
        );
        assert_eq!(out_down.injected, 2);
        assert!(inj.last_touch_down);
        assert!(inj.held_state().has_any());

        // Secondary pointer is ignored in mouse fallback mode.
        let out_p1 = inj.dispatch(
            InputEvent::TouchPoint {
                pointer_id: 1,
                action: TouchAction::Down,
                x_norm: 15000,
                y_norm: 15000,
                pressure: 100,
            },
            110,
        );
        assert_eq!(out_p1.injected, 0);

        let out_up = inj.dispatch(
            InputEvent::TouchPoint {
                pointer_id: 0,
                action: TouchAction::Up,
                x_norm: 5000,
                y_norm: 5000,
                pressure: 100,
            },
            120,
        );
        assert_eq!(out_up.injected, 2);
        assert!(!inj.last_touch_down);
        assert!(!inj.held_state().has_any());
    }
}
