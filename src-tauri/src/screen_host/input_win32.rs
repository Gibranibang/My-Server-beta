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

use super::capture_dxgi::{map_norm_to_virtual_desktop, VirtualDesktopBounds};
use myserver_stream_proto::input::{
    clamp_rel_delta, clamp_scroll_delta, sanitize_unicode_text, DeadManWatchdog, InputEvent,
    MouseButton, TouchAction, DEFAULT_DEAD_MAN_TIMEOUT_MS,
};
use myserver_stream_proto::security::PermissionMode;
use myserver_stream_proto::signaling::MonitorInfo;
use std::collections::HashSet;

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

    pub fn has_any(&self) -> bool {
        self.held_mouse_mask != 0 || !self.held_keys.is_empty()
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
    use windows::Win32::Foundation::{CloseHandle, HANDLE};
    use windows::Win32::Security::{
        GetTokenInformation, TokenElevation, TOKEN_ELEVATION, TOKEN_QUERY,
    };
    use windows::Win32::System::Threading::{
        GetCurrentProcess, OpenProcess, OpenProcessToken, PROCESS_QUERY_LIMITED_INFORMATION,
    };
    use windows::Win32::UI::Input::KeyboardAndMouse::{
        SendInput, INPUT, INPUT_0, INPUT_KEYBOARD, INPUT_MOUSE, KEYBDINPUT, KEYEVENTF_EXTENDEDKEY,
        KEYEVENTF_KEYUP, KEYEVENTF_SCANCODE, KEYEVENTF_UNICODE, MOUSEEVENTF_ABSOLUTE,
        MOUSEEVENTF_HWHEEL, MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP, MOUSEEVENTF_MIDDLEDOWN,
        MOUSEEVENTF_MIDDLEUP, MOUSEEVENTF_MOVE, MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP,
        MOUSEEVENTF_VIRTUALDESK, MOUSEEVENTF_WHEEL, MOUSEEVENTF_XDOWN, MOUSEEVENTF_XUP,
        MOUSEINPUT, VIRTUAL_KEY,
    };
    use windows::Win32::UI::WindowsAndMessaging::{GetForegroundWindow, GetWindowThreadProcessId};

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

    pub fn inject_unicode_text(text: &str) -> (usize, bool) {
        (text.encode_utf16().count() * 2, false)
    }
}

pub struct Win32InputInjector {
    config: InputInjectorConfig,
    active_monitor: MonitorInfo,
    virtual_bounds: VirtualDesktopBounds,
    held: HeldInputState,
    watchdog: DeadManWatchdog,
    last_touch_down: bool,
}

impl Win32InputInjector {
    pub fn new(
        config: InputInjectorConfig,
        active_monitor: MonitorInfo,
        virtual_bounds: VirtualDesktopBounds,
    ) -> Self {
        let watchdog = DeadManWatchdog::new(config.dead_man_timeout_ms);
        Self {
            config,
            active_monitor,
            virtual_bounds,
            held: HeldInputState::default(),
            watchdog,
            last_touch_down: false,
        }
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
        self.active_monitor = active_monitor;
        self.virtual_bounds = virtual_bounds;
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
                self.held.set_key(scancode, extended, pressed);
                let (n, blocked) = backend::inject_key_scancode(scancode, pressed, extended);
                outcome.injected = n;
                outcome.uipi_blocked = blocked;
                self.watchdog.on_input(now_ms, self.held.has_any());
            }
            InputEvent::UnicodeText { text } => {
                let clean = sanitize_unicode_text(&text);
                if !clean.is_empty() {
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
                ..
            } => {
                if pointer_id == 0 {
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
                                let (n2, b2) = backend::inject_mouse_button(MouseButton::Left, true);
                                outcome.injected += n2;
                                outcome.uipi_blocked |= b2;
                            }
                        }
                        TouchAction::Up | TouchAction::Cancel => {
                            if self.last_touch_down {
                                self.last_touch_down = false;
                                self.held.set_mouse(MouseButton::Left, false);
                                let (n2, b2) = backend::inject_mouse_button(MouseButton::Left, false);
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
        self.last_touch_down = false;
        self.watchdog.reset(now_ms);
        released
    }
}

impl Drop for Win32InputInjector {
    fn drop(&mut self) {
        if self.held.has_any() {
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
}
