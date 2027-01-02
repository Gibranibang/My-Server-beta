use std::sync::atomic::{AtomicBool, Ordering};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum ExplorerHotkeyAction {
    Copy,
    Paste,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct ExplorerHotkeyEvent {
    pub action: ExplorerHotkeyAction,
    pub fg_hwnd: isize,
    pub top_tab_hwnd: isize,
}

#[allow(dead_code)]
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ViewerHookAction {
    ShortcutQuit,
    ShortcutToggleLock,
    ShortcutToggleFullscreen,
    ShortcutToggleHud,
    ReleaseAll,
    KeyScancode {
        scancode: u16,
        pressed: bool,
        extended: bool,
    },
    Diag {
        kind: u8,
        n_code: i32,
        vk_code: u32,
        scan_code: u32,
        w_param: usize,
        flags: u32,
        fg_hwnd: isize,
        target_hwnd: isize,
        matched_fg: bool,
        blocked: bool,
    },
    Status(String),
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ViewerHookEvent {
    pub window_label: String,
    pub action: ViewerHookAction,
}

static HOOK_ENABLED: AtomicBool = AtomicBool::new(true);

pub fn set_explorer_hotkey_enabled(enabled: bool) {
    HOOK_ENABLED.store(enabled, Ordering::SeqCst);
}

pub fn is_explorer_hotkey_enabled() -> bool {
    HOOK_ENABLED.load(Ordering::SeqCst)
}

#[cfg(target_os = "windows")]
mod imp {
    use super::{
        ExplorerHotkeyAction, ExplorerHotkeyEvent, ViewerHookAction, ViewerHookEvent, HOOK_ENABLED,
    };
    use serde::{Deserialize, Serialize};
    use std::ffi::c_void;
    use std::io::{BufRead, BufReader, Write};
    use std::process::{Child, ChildStdin, Command, Stdio};
    use std::sync::atomic::{AtomicBool, AtomicIsize, AtomicU16, AtomicU32, AtomicU8, Ordering};
    use std::sync::{mpsc, Mutex};

    const WH_KEYBOARD_LL: i32 = 13;
    const WM_KEYDOWN: usize = 0x0100;
    const WM_KEYUP: usize = 0x0101;
    const WM_SYSKEYDOWN: usize = 0x0104;
    const WM_SYSKEYUP: usize = 0x0105;
    const WM_QUIT: u32 = 0x0012;

    const VK_TAB: u32 = 0x09;
    const VK_SHIFT: i32 = 0x10;
    const VK_CONTROL: i32 = 0x11;
    const VK_MENU: i32 = 0x12;
    const VK_ESCAPE: u32 = 0x1B;
    const VK_SPACE: u32 = 0x20;
    const VK_SNAPSHOT: u32 = 0x2C;
    const VK_C: u32 = 0x43;
    const VK_F: u32 = 0x46;
    const VK_H: u32 = 0x48;
    const VK_Q: u32 = 0x51;
    const VK_V: u32 = 0x56;
    const VK_Z: u32 = 0x5A;
    const VK_LWIN: i32 = 0x5B;
    const VK_RWIN: i32 = 0x5C;
    const VK_F4: u32 = 0x73;
    const VK_LSHIFT: i32 = 0xA0;
    const VK_RSHIFT: i32 = 0xA1;
    const VK_LCONTROL: i32 = 0xA2;
    const VK_RCONTROL: i32 = 0xA3;
    const VK_LMENU: i32 = 0xA4;
    const VK_RMENU: i32 = 0xA5;
    const LLKHF_ALTDOWN: u32 = 0x20;
    const GA_ROOT: u32 = 2;
    const GA_ROOTOWNER: u32 = 3;
    const GW_OWNER: u32 = 4;
    const PM_NOREMOVE: u32 = 0;
    const THREAD_PRIORITY_TIME_CRITICAL: i32 = 15;
    const VIEWER_DIAG_MAX_EVENTS: u32 = 40;
    const VIEWER_RAW_DIAG_MAX_EVENTS: u32 = 40;
    const DWMWA_CLOAKED: u32 = 14;
    const PROCESS_QUERY_LIMITED_INFORMATION: u32 = 0x1000;
    const CREATE_NO_WINDOW: u32 = 0x0800_0000;

    const BIT_LWIN: u16 = 1u16 << 0;
    const BIT_RWIN: u16 = 1u16 << 1;
    const BIT_TAB: u16 = 1u16 << 2;
    const BIT_F4: u16 = 1u16 << 3;
    const BIT_ESC: u16 = 1u16 << 4;
    const BIT_SPACE: u16 = 1u16 << 5;
    const BIT_PRINTSCREEN: u16 = 1u16 << 6;
    const BIT_LALT: u16 = 1u16 << 7;
    const BIT_RALT: u16 = 1u16 << 8;

    const MOD_LCTRL: u8 = 1u8 << 0;
    const MOD_RCTRL: u8 = 1u8 << 1;
    const MOD_LALT: u8 = 1u8 << 2;
    const MOD_RALT: u8 = 1u8 << 3;
    const MOD_LSHIFT: u8 = 1u8 << 4;
    const MOD_RSHIFT: u8 = 1u8 << 5;
    const MOD_CTRL_ANY: u8 = MOD_LCTRL | MOD_RCTRL;
    const MOD_ALT_ANY: u8 = MOD_LALT | MOD_RALT;
    const MOD_SHIFT_ANY: u8 = MOD_LSHIFT | MOD_RSHIFT;

    #[repr(C)]
    struct KbdLlHookStruct {
        vk_code: u32,
        scan_code: u32,
        flags: u32,
        time: u32,
        dw_extra_info: usize,
    }

    // "ShellTabWindowClass\0" in UTF-16LE (zero-allocation in hook callback)
    const SHELL_TAB_WINDOW_CLASS_UTF16: &[u16] = &[
        b'S' as u16, b'h' as u16, b'e' as u16, b'l' as u16, b'l' as u16, b'T' as u16,
        b'a' as u16, b'b' as u16, b'W' as u16, b'i' as u16, b'n' as u16, b'd' as u16,
        b'o' as u16, b'w' as u16, b'C' as u16, b'l' as u16, b'a' as u16, b's' as u16,
        b's' as u16, 0,
    ];

    #[repr(C)]
    #[derive(Clone, Copy)]
    struct Point {
        x: i32,
        y: i32,
    }

    #[repr(C)]
    struct Rect {
        left: i32,
        top: i32,
        right: i32,
        bottom: i32,
    }

    #[repr(C)]
    struct Msg {
        hwnd: *mut c_void,
        message: u32,
        w_param: usize,
        l_param: isize,
        time: u32,
        pt: Point,
        l_private: u32,
    }

    type HookProc = unsafe extern "system" fn(i32, usize, isize) -> isize;

    #[allow(non_snake_case)]
    #[link(name = "user32")]
    unsafe extern "system" {
        fn SetWindowsHookExW(
            idHook: i32,
            lpfn: HookProc,
            hmod: *mut c_void,
            dwThreadId: u32,
        ) -> *mut c_void;
        fn UnhookWindowsHookEx(hhk: *mut c_void) -> i32;
        fn CallNextHookEx(
            hhk: *mut c_void,
            nCode: i32,
            wParam: usize,
            lParam: isize,
        ) -> isize;
        fn GetMessageW(
            lpMsg: *mut Msg,
            hWnd: *mut c_void,
            wMsgFilterMin: u32,
            wMsgFilterMax: u32,
        ) -> i32;
        fn PeekMessageW(
            lpMsg: *mut Msg,
            hWnd: *mut c_void,
            wMsgFilterMin: u32,
            wMsgFilterMax: u32,
            wRemoveMsg: u32,
        ) -> i32;
        fn TranslateMessage(lpMsg: *const Msg) -> i32;
        fn DispatchMessageW(lpMsg: *const Msg) -> isize;
        fn PostThreadMessageW(
            idThread: u32,
            Msg: u32,
            wParam: usize,
            lParam: isize,
        ) -> i32;
        fn GetAsyncKeyState(vKey: i32) -> i16;
        fn GetForegroundWindow() -> *mut c_void;
        fn GetAncestor(hwnd: *mut c_void, gaFlags: u32) -> *mut c_void;
        fn IsChild(hWndParent: *mut c_void, hWnd: *mut c_void) -> i32;
        fn GetWindow(hWnd: *mut c_void, uCmd: u32) -> *mut c_void;
        fn GetWindowThreadProcessId(hWnd: *mut c_void, lpdwProcessId: *mut u32) -> u32;
        fn GetClassNameW(
            hWnd: *mut c_void,
            lpClassName: *mut u16,
            nMaxCount: i32,
        ) -> i32;
        fn FindWindowExW(
            hWndParent: *mut c_void,
            hWndChildAfter: *mut c_void,
            lpszClass: *const u16,
            lpszWindow: *const u16,
        ) -> *mut c_void;
        fn IsWindowVisible(hWnd: *mut c_void) -> i32;
        fn GetWindowRect(hWnd: *mut c_void, lpRect: *mut Rect) -> i32;
    }

    #[allow(non_snake_case)]
    #[link(name = "dwmapi")]
    unsafe extern "system" {
        fn DwmGetWindowAttribute(
            hwnd: *mut c_void,
            dwAttribute: u32,
            pvAttribute: *mut c_void,
            cbAttribute: u32,
        ) -> i32;
    }

    #[allow(non_snake_case)]
    #[link(name = "kernel32")]
    unsafe extern "system" {
        fn GetModuleHandleW(lpModuleName: *const u16) -> *mut c_void;
        fn GetCurrentThreadId() -> u32;
        fn GetCurrentThread() -> *mut c_void;
        fn SetThreadPriority(hThread: *mut c_void, nPriority: i32) -> i32;
        fn GetLastError() -> u32;
        fn OpenProcess(
            dwDesiredAccess: u32,
            bInheritHandle: i32,
            dwProcessId: u32,
        ) -> *mut c_void;
        fn QueryFullProcessImageNameW(
            hProcess: *mut c_void,
            dwFlags: u32,
            lpExeName: *mut u16,
            lpdwSize: *mut u32,
        ) -> i32;
        fn CloseHandle(hObject: *mut c_void) -> i32;
    }

    #[derive(Debug, Serialize, Deserialize)]
    #[serde(tag = "cmd", rename_all = "snake_case")]
    enum HelperInCmd {
        SetTarget { hwnd: isize, active: bool },
        Stop,
    }

    #[derive(Debug, Serialize, Deserialize)]
    #[serde(tag = "kind", rename_all = "snake_case")]
    enum HelperOutMsg {
        Status {
            msg: String,
        },
        Shortcut {
            action: String,
        },
        ReleaseAll,
        Key {
            scancode: u16,
            pressed: bool,
            extended: bool,
        },
        Diag {
            k: u8,
            nc: i32,
            vk: u32,
            sc: u32,
            wp: usize,
            flags: u32,
            fg: isize,
            target: isize,
            matched_fg: bool,
            blocked: bool,
        },
    }

    struct ViewerHelperHandle {
        generation: u64,
        pid: u32,
        stdin: Option<ChildStdin>,
        child: Child,
        _job: Option<crate::screen_supervisor::WindowsJobGuard>,
    }

    static HOOK_THREAD_ID: AtomicU32 = AtomicU32::new(0);
    static HOOK_SENDER: Mutex<Option<mpsc::SyncSender<ExplorerHotkeyEvent>>> = Mutex::new(None);

    // Parent-side state managing the separate-process `myserver-screen.exe --viewer-kbd-hook` helper.
    static VIEWER_HELPER_GEN: Mutex<u64> = Mutex::new(0);
    static VIEWER_HELPER: Mutex<Option<ViewerHelperHandle>> = Mutex::new(None);
    static VIEWER_CAPTURE_LABEL: Mutex<String> = Mutex::new(String::new());
    static VIEWER_HOOK_SENDER: Mutex<Option<mpsc::SyncSender<ViewerHookAction>>> = Mutex::new(None);

    // Helper-side state used strictly inside the isolated `myserver-screen.exe --viewer-kbd-hook` process.
    static HELPER_CAPTURE_ACTIVE: AtomicBool = AtomicBool::new(false);
    static HELPER_CAPTURE_HWND: AtomicIsize = AtomicIsize::new(0);
    static HELPER_HELD_MASK: AtomicU16 = AtomicU16::new(0);
    static HELPER_MOD_MASK: AtomicU8 = AtomicU8::new(0);
    static HELPER_LAST_SHORTCUT_VK: AtomicU32 = AtomicU32::new(0);
    static HELPER_RAW_DIAG_BUDGET: AtomicU32 = AtomicU32::new(0);
    static HELPER_DIAG_BUDGET: AtomicU32 = AtomicU32::new(0);
    static HELPER_OUT_TX: Mutex<Option<mpsc::SyncSender<HelperOutMsg>>> = Mutex::new(None);

    fn dispatch_viewer_action(action: ViewerHookAction) {
        if let Ok(guard) = VIEWER_HOOK_SENDER.try_lock() {
            if let Some(tx) = guard.as_ref() {
                let _ = tx.try_send(action);
            }
        }
    }

    fn helper_emit(msg: HelperOutMsg) {
        if let Ok(guard) = HELPER_OUT_TX.try_lock() {
            if let Some(tx) = guard.as_ref() {
                let _ = tx.try_send(msg);
            }
        }
    }

    fn consume_budget(counter: &AtomicU32) -> bool {
        counter
            .fetch_update(Ordering::Relaxed, Ordering::Relaxed, |v| v.checked_sub(1))
            .is_ok()
    }

    fn parse_hwnd_arg(raw: &str) -> Option<isize> {
        let s = raw.trim();
        if let Some(hex) = s.strip_prefix("0x").or_else(|| s.strip_prefix("0X")) {
            usize::from_str_radix(hex, 16).ok().map(|v| v as isize)
        } else {
            s.parse::<usize>()
                .ok()
                .map(|v| v as isize)
                .or_else(|| s.parse::<isize>().ok())
        }
    }

    fn query_process_exe_name(pid: u32) -> String {
        if pid == 0 {
            return "?".to_string();
        }
        let proc_handle = unsafe { OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid) };
        if proc_handle.is_null() {
            return "denied".to_string();
        }
        let mut buf = [0u16; 260];
        let mut len = buf.len() as u32;
        let ok = unsafe { QueryFullProcessImageNameW(proc_handle, 0, buf.as_mut_ptr(), &mut len) };
        unsafe {
            CloseHandle(proc_handle);
        }
        if ok == 0 || len == 0 {
            return "?".to_string();
        }
        let full = String::from_utf16_lossy(&buf[..len as usize]);
        full.rsplit(['\\', '/']).next().unwrap_or(&full).to_string()
    }

    pub fn foreground_window_hwnd() -> isize {
        unsafe { GetForegroundWindow() as isize }
    }

    pub fn describe_hwnd(hwnd_val: isize) -> String {
        if hwnd_val == 0 {
            return "0x0".to_string();
        }
        let hwnd = hwnd_val as *mut c_void;
        let mut buf = [0u16; 64];
        let len = unsafe { GetClassNameW(hwnd, buf.as_mut_ptr(), buf.len() as i32) };
        let class_name = if len > 0 {
            String::from_utf16_lossy(&buf[..len as usize])
        } else {
            "?".to_string()
        };
        let mut pid: u32 = 0;
        unsafe {
            GetWindowThreadProcessId(hwnd, &mut pid);
        }
        let exe = query_process_exe_name(pid);
        let vis = unsafe { IsWindowVisible(hwnd) } != 0;
        let mut cloaked: u32 = 0;
        let dwm_hr = unsafe {
            DwmGetWindowAttribute(
                hwnd,
                DWMWA_CLOAKED,
                (&mut cloaked as *mut u32) as *mut c_void,
                core::mem::size_of::<u32>() as u32,
            )
        };
        let cloak_str = if dwm_hr == 0 {
            format!("{}", cloaked)
        } else {
            "?".to_string()
        };
        let mut rect = Rect {
            left: 0,
            top: 0,
            right: 0,
            bottom: 0,
        };
        let has_rect = unsafe { GetWindowRect(hwnd, &mut rect) } != 0;
        if has_rect {
            format!(
                "0x{:x}(class={},pid={},exe={},vis={},cloak={},rect={},{},{},{})",
                hwnd_val as usize,
                class_name,
                pid,
                exe,
                vis,
                cloak_str,
                rect.left,
                rect.top,
                rect.right,
                rect.bottom
            )
        } else {
            format!(
                "0x{:x}(class={},pid={},exe={},vis={},cloak={})",
                hwnd_val as usize, class_name, pid, exe, vis, cloak_str
            )
        }
    }

    fn is_target_foreground(fg: *mut c_void, target_hwnd: isize) -> bool {
        if fg.is_null() || target_hwnd == 0 {
            return false;
        }
        if fg as isize == target_hwnd {
            return true;
        }
        let target_ptr = target_hwnd as *mut c_void;
        if unsafe { IsChild(target_ptr, fg) } != 0 {
            return true;
        }
        let root = unsafe { GetAncestor(fg, GA_ROOT) } as isize;
        if root == target_hwnd {
            return true;
        }
        let owner = unsafe { GetAncestor(fg, GA_ROOTOWNER) } as isize;
        if owner == target_hwnd {
            return true;
        }
        let mut cur = fg;
        for _ in 0..4 {
            let next = unsafe { GetWindow(cur, GW_OWNER) };
            if next.is_null() {
                break;
            }
            if next as isize == target_hwnd {
                return true;
            }
            let next_root = unsafe { GetAncestor(next, GA_ROOT) } as isize;
            if next_root == target_hwnd {
                return true;
            }
            cur = next;
        }
        false
    }

    fn map_viewer_system_key(vk_code: u32) -> Option<(u16, u16, bool, bool)> {
        if vk_code == VK_LWIN as u32 {
            Some((BIT_LWIN, 0x5B, true, false))
        } else if vk_code == VK_RWIN as u32 {
            Some((BIT_RWIN, 0x5C, true, false))
        } else if vk_code == VK_LMENU as u32 {
            Some((BIT_LALT, 0x38, false, false))
        } else if vk_code == VK_RMENU as u32 {
            Some((BIT_RALT, 0x38, true, false))
        } else if vk_code == VK_ESCAPE {
            Some((BIT_ESC, 0x01, false, false))
        } else if vk_code == VK_TAB {
            Some((BIT_TAB, 0x0F, false, true))
        } else if vk_code == VK_F4 {
            Some((BIT_F4, 0x3E, false, true))
        } else if vk_code == VK_SPACE {
            Some((BIT_SPACE, 0x39, false, true))
        } else if vk_code == VK_SNAPSHOT {
            Some((BIT_PRINTSCREEN, 0x37, true, false))
        } else {
            None
        }
    }

    fn clear_helper_input_state(emit_release_all: bool) {
        let prev_held = HELPER_HELD_MASK.swap(0, Ordering::SeqCst);
        HELPER_MOD_MASK.store(0, Ordering::SeqCst);
        HELPER_LAST_SHORTCUT_VK.store(0, Ordering::Relaxed);
        if emit_release_all && prev_held != 0 {
            helper_emit(HelperOutMsg::ReleaseAll);
        }
    }

    fn update_helper_mod_mask(vk_code: u32, is_down: bool, is_up: bool) -> u8 {
        let bit = if vk_code == VK_LCONTROL as u32 || vk_code == VK_CONTROL as u32 {
            MOD_LCTRL
        } else if vk_code == VK_RCONTROL as u32 {
            MOD_RCTRL
        } else if vk_code == VK_LMENU as u32 || vk_code == VK_MENU as u32 {
            MOD_LALT
        } else if vk_code == VK_RMENU as u32 {
            MOD_RALT
        } else if vk_code == VK_LSHIFT as u32 || vk_code == VK_SHIFT as u32 {
            MOD_LSHIFT
        } else if vk_code == VK_RSHIFT as u32 {
            MOD_RSHIFT
        } else {
            0
        };
        if bit != 0 {
            if is_down {
                return HELPER_MOD_MASK.fetch_or(bit, Ordering::Relaxed) | bit;
            } else if is_up {
                return HELPER_MOD_MASK.fetch_and(!bit, Ordering::Relaxed) & !bit;
            }
        }
        HELPER_MOD_MASK.load(Ordering::Relaxed)
    }

    // Runs exclusively inside the isolated `myserver-screen.exe --viewer-kbd-hook` process.
    // Strictly avoids WindowFromPoint, allocations, blocking locks, and file I/O.
    unsafe extern "system" fn helper_low_level_keyboard_proc(
        n_code: i32,
        w_param: usize,
        l_param: isize,
    ) -> isize {
        if n_code < 0 || l_param == 0 || !HELPER_CAPTURE_ACTIVE.load(Ordering::Relaxed) {
            return unsafe { CallNextHookEx(core::ptr::null_mut(), n_code, w_param, l_param) };
        }
        let kbd = unsafe { &*(l_param as *const KbdLlHookStruct) };
        let target_hwnd = HELPER_CAPTURE_HWND.load(Ordering::Relaxed);
        let fg = unsafe { GetForegroundWindow() };
        let fg_val = fg as isize;
        let matched_fg = is_target_foreground(fg, target_hwnd);
        let is_down = w_param == WM_KEYDOWN || w_param == WM_SYSKEYDOWN;
        let is_up = w_param == WM_KEYUP || w_param == WM_SYSKEYUP;

        let mod_mask = update_helper_mod_mask(kbd.vk_code, is_down, is_up);

        if is_up && HELPER_LAST_SHORTCUT_VK.load(Ordering::Relaxed) == kbd.vk_code {
            HELPER_LAST_SHORTCUT_VK.store(0, Ordering::Relaxed);
        }

        let raw_logged = consume_budget(&HELPER_RAW_DIAG_BUDGET);
        let mut blocked = false;
        let mut emit_decision_diag = false;

        if matched_fg {
            let ctrl_down = (mod_mask & MOD_CTRL_ANY) != 0
                || unsafe { GetAsyncKeyState(VK_CONTROL) } < 0
                || unsafe { GetAsyncKeyState(VK_LCONTROL) } < 0
                || unsafe { GetAsyncKeyState(VK_RCONTROL) } < 0;
            let alt_down = (mod_mask & MOD_ALT_ANY) != 0
                || (kbd.flags & LLKHF_ALTDOWN) != 0
                || unsafe { GetAsyncKeyState(VK_MENU) } < 0
                || unsafe { GetAsyncKeyState(VK_LMENU) } < 0
                || unsafe { GetAsyncKeyState(VK_RMENU) } < 0;
            let shift_down = (mod_mask & MOD_SHIFT_ANY) != 0
                || unsafe { GetAsyncKeyState(VK_SHIFT) } < 0
                || unsafe { GetAsyncKeyState(VK_LSHIFT) } < 0
                || unsafe { GetAsyncKeyState(VK_RSHIFT) } < 0;

            if is_down && ctrl_down && alt_down && shift_down {
                let shortcut_name = match kbd.vk_code {
                    VK_Q => Some("quit"),
                    VK_Z => Some("toggle_lock"),
                    VK_F => Some("toggle_fullscreen"),
                    VK_H => Some("toggle_hud"),
                    _ => None,
                };
                if let Some(action) = shortcut_name {
                    blocked = true;
                    emit_decision_diag = true;
                    if HELPER_LAST_SHORTCUT_VK.swap(kbd.vk_code, Ordering::Relaxed) != kbd.vk_code
                    {
                        if kbd.vk_code == VK_Q {
                            HELPER_CAPTURE_ACTIVE.store(false, Ordering::SeqCst);
                            clear_helper_input_state(false);
                        }
                        helper_emit(HelperOutMsg::Shortcut {
                            action: action.to_string(),
                        });
                    }
                }
            }

            if !blocked {
                if let Some((bit, scancode, extended, requires_alt)) =
                    map_viewer_system_key(kbd.vk_code)
                {
                    if is_down {
                        if !requires_alt || alt_down {
                            let prev = HELPER_HELD_MASK.fetch_or(bit, Ordering::SeqCst);
                            let is_alt_bit = bit == BIT_LALT || bit == BIT_RALT;
                            if !(is_alt_bit && (prev & bit) != 0) {
                                emit_decision_diag = true;
                                helper_emit(HelperOutMsg::Key {
                                    scancode,
                                    pressed: true,
                                    extended,
                                });
                            }
                            blocked = true;
                        } else if kbd.vk_code == VK_TAB {
                            emit_decision_diag = true;
                        }
                    } else if is_up {
                        if (HELPER_HELD_MASK.fetch_and(!bit, Ordering::SeqCst) & bit) != 0 {
                            helper_emit(HelperOutMsg::Key {
                                scancode,
                                pressed: false,
                                extended,
                            });
                            blocked = true;
                        }
                    }
                }
            }
        } else {
            clear_helper_input_state(true);
            if is_down && target_hwnd != 0 && map_viewer_system_key(kbd.vk_code).is_some() {
                emit_decision_diag = true;
            }
        }

        if raw_logged || (emit_decision_diag && consume_budget(&HELPER_DIAG_BUDGET)) {
            helper_emit(HelperOutMsg::Diag {
                k: if raw_logged { 0 } else { 1 },
                nc: n_code,
                vk: kbd.vk_code,
                sc: kbd.scan_code,
                wp: w_param,
                flags: kbd.flags,
                fg: fg_val,
                target: target_hwnd,
                matched_fg,
                blocked,
            });
        }

        if blocked {
            return 1;
        }
        unsafe { CallNextHookEx(core::ptr::null_mut(), n_code, w_param, l_param) }
    }

    fn apply_helper_target(hwnd: isize, active: bool) {
        let enable = active && hwnd != 0;
        let was_active = HELPER_CAPTURE_ACTIVE.load(Ordering::SeqCst);
        HELPER_CAPTURE_HWND.store(hwnd, Ordering::SeqCst);
        if enable {
            if !was_active {
                HELPER_RAW_DIAG_BUDGET.store(VIEWER_RAW_DIAG_MAX_EVENTS, Ordering::Relaxed);
                HELPER_DIAG_BUDGET.store(VIEWER_DIAG_MAX_EVENTS, Ordering::Relaxed);
                clear_helper_input_state(false);
            }
            HELPER_CAPTURE_ACTIVE.store(true, Ordering::SeqCst);
        } else {
            HELPER_CAPTURE_ACTIVE.store(false, Ordering::SeqCst);
            HELPER_RAW_DIAG_BUDGET.store(0, Ordering::Relaxed);
            HELPER_DIAG_BUDGET.store(0, Ordering::Relaxed);
            clear_helper_input_state(false);
        }
    }

    pub fn run_viewer_hook_helper_cli<I>(args: I) -> Result<(), String>
    where
        I: IntoIterator<Item = String>,
    {
        use windows::Win32::Foundation::CloseHandle as WinCloseHandle;
        use windows::Win32::System::Threading::{
            OpenProcess as WinOpenProcess, WaitForSingleObject, INFINITE, PROCESS_SYNCHRONIZE,
        };

        let argv: Vec<String> = args.into_iter().collect();
        let mut parent_pid: Option<u32> = None;
        let mut initial_hwnd: isize = 0;
        let mut i = 0usize;
        while i < argv.len() {
            match argv[i].as_str() {
                "--parent-pid" => {
                    i += 1;
                    if let Some(v) = argv.get(i) {
                        parent_pid = v.trim().parse::<u32>().ok();
                    }
                }
                "--target-hwnd" => {
                    i += 1;
                    if let Some(v) = argv.get(i) {
                        if let Some(h) = parse_hwnd_arg(v) {
                            initial_hwnd = h;
                        }
                    }
                }
                _ => {}
            }
            i += 1;
        }

        let self_pid = std::process::id();
        let main_tid = unsafe { GetCurrentThreadId() };

        let (out_tx, out_rx) = mpsc::sync_channel::<HelperOutMsg>(128);
        if let Ok(mut guard) = HELPER_OUT_TX.lock() {
            *guard = Some(out_tx.clone());
        }

        let writer_handle = std::thread::Builder::new()
            .name("myserver-kbd-hook-stdout".to_string())
            .spawn(move || {
                let stdout = std::io::stdout();
                let mut handle = stdout.lock();
                while let Ok(msg) = out_rx.recv() {
                    if let Ok(line) = serde_json::to_string(&msg) {
                        if writeln!(handle, "{line}").is_err() || handle.flush().is_err() {
                            break;
                        }
                    }
                }
            })
            .ok();

        if let Some(ppid) = parent_pid {
            let _ = std::thread::Builder::new()
                .name("myserver-kbd-hook-watchdog".to_string())
                .spawn(move || {
                    let Ok(proc_handle) = (unsafe { WinOpenProcess(PROCESS_SYNCHRONIZE, false, ppid) })
                    else {
                        HELPER_CAPTURE_ACTIVE.store(false, Ordering::SeqCst);
                        unsafe {
                            PostThreadMessageW(main_tid, WM_QUIT, 0, 0);
                        }
                        return;
                    };
                    unsafe {
                        let _ = WaitForSingleObject(proc_handle, INFINITE);
                        let _ = WinCloseHandle(proc_handle);
                    }
                    HELPER_CAPTURE_ACTIVE.store(false, Ordering::SeqCst);
                    unsafe {
                        PostThreadMessageW(main_tid, WM_QUIT, 0, 0);
                    }
                });
        }

        let _ = std::thread::Builder::new()
            .name("myserver-kbd-hook-stdin".to_string())
            .spawn(move || {
                let stdin = std::io::stdin();
                let reader = BufReader::new(stdin.lock());
                for line_res in reader.lines() {
                    let Ok(line) = line_res else {
                        break;
                    };
                    let trimmed = line.trim();
                    if trimmed.is_empty() {
                        continue;
                    }
                    match serde_json::from_str::<HelperInCmd>(trimmed) {
                        Ok(HelperInCmd::SetTarget { hwnd, active }) => {
                            apply_helper_target(hwnd, active);
                        }
                        Ok(HelperInCmd::Stop) => {
                            break;
                        }
                        Err(_) => {}
                    }
                }
                apply_helper_target(0, false);
                unsafe {
                    PostThreadMessageW(main_tid, WM_QUIT, 0, 0);
                }
            });

        apply_helper_target(initial_hwnd, initial_hwnd != 0);

        let _ = unsafe { SetThreadPriority(GetCurrentThread(), THREAD_PRIORITY_TIME_CRITICAL) };
        let mut init_msg = Msg {
            hwnd: core::ptr::null_mut(),
            message: 0,
            w_param: 0,
            l_param: 0,
            time: 0,
            pt: Point { x: 0, y: 0 },
            l_private: 0,
        };
        unsafe {
            PeekMessageW(&mut init_msg, core::ptr::null_mut(), 0, 0, PM_NOREMOVE);
        }

        let hmod = unsafe { GetModuleHandleW(core::ptr::null()) };
        let mut used_hmod = hmod;
        let mut hook = unsafe {
            SetWindowsHookExW(WH_KEYBOARD_LL, helper_low_level_keyboard_proc, hmod, 0)
        };
        if hook.is_null() {
            used_hmod = core::ptr::null_mut();
            hook = unsafe {
                SetWindowsHookExW(
                    WH_KEYBOARD_LL,
                    helper_low_level_keyboard_proc,
                    core::ptr::null_mut(),
                    0,
                )
            };
        }
        if hook.is_null() {
            let err = unsafe { GetLastError() };
            let _ = out_tx.try_send(HelperOutMsg::Status {
                msg: format!(
                    "viewer_hook_helper: SetWindowsHookExW FAILED err={} pid={} tid={}",
                    err, self_pid, main_tid
                ),
            });
            if let Ok(mut guard) = HELPER_OUT_TX.lock() {
                *guard = None;
            }
            drop(out_tx);
            if let Some(wh) = writer_handle {
                let _ = wh.join();
            }
            return Err(format!("SetWindowsHookExW failed err={err}"));
        }

        let _ = out_tx.try_send(HelperOutMsg::Status {
            msg: format!(
                "viewer_hook_helper: installed ok pid={} tid={} hook=0x{:x} hmod=0x{:x} target=0x{:x}",
                self_pid, main_tid, hook as usize, used_hmod as usize, initial_hwnd as usize
            ),
        });

        let mut msg = Msg {
            hwnd: core::ptr::null_mut(),
            message: 0,
            w_param: 0,
            l_param: 0,
            time: 0,
            pt: Point { x: 0, y: 0 },
            l_private: 0,
        };
        let mut loop_ret;
        loop {
            loop_ret = unsafe { GetMessageW(&mut msg, core::ptr::null_mut(), 0, 0) };
            if loop_ret <= 0 {
                break;
            }
            unsafe {
                TranslateMessage(&msg);
                DispatchMessageW(&msg);
            }
        }

        unsafe {
            UnhookWindowsHookEx(hook);
        }
        let _ = out_tx.try_send(HelperOutMsg::Status {
            msg: format!(
                "viewer_hook_helper: unhooked ret={} pid={} tid={}",
                loop_ret, self_pid, main_tid
            ),
        });
        if let Ok(mut guard) = HELPER_OUT_TX.lock() {
            *guard = None;
        }
        drop(out_tx);
        if let Some(wh) = writer_handle {
            let _ = wh.join();
        }
        Ok(())
    }

    fn helper_msg_to_action(msg: HelperOutMsg) -> Option<ViewerHookAction> {
        match msg {
            HelperOutMsg::Status { msg } => Some(ViewerHookAction::Status(msg)),
            HelperOutMsg::Shortcut { action } => match action.as_str() {
                "quit" => Some(ViewerHookAction::ShortcutQuit),
                "toggle_lock" => Some(ViewerHookAction::ShortcutToggleLock),
                "toggle_fullscreen" => Some(ViewerHookAction::ShortcutToggleFullscreen),
                "toggle_hud" => Some(ViewerHookAction::ShortcutToggleHud),
                _ => None,
            },
            HelperOutMsg::ReleaseAll => Some(ViewerHookAction::ReleaseAll),
            HelperOutMsg::Key {
                scancode,
                pressed,
                extended,
            } => Some(ViewerHookAction::KeyScancode {
                scancode,
                pressed,
                extended,
            }),
            HelperOutMsg::Diag {
                k,
                nc,
                vk,
                sc,
                wp,
                flags,
                fg,
                target,
                matched_fg,
                blocked,
            } => Some(ViewerHookAction::Diag {
                kind: k,
                n_code: nc,
                vk_code: vk,
                scan_code: sc,
                w_param: wp,
                flags,
                fg_hwnd: fg,
                target_hwnd: target,
                matched_fg,
                blocked,
            }),
        }
    }

    fn write_helper_cmd(stdin: &mut ChildStdin, cmd: &HelperInCmd) -> bool {
        let Ok(line) = serde_json::to_string(cmd) else {
            return false;
        };
        writeln!(stdin, "{line}").is_ok() && stdin.flush().is_ok()
    }

    fn stop_viewer_helper() {
        let taken = {
            let mut gen_guard = VIEWER_HELPER_GEN.lock().unwrap_or_else(|e| e.into_inner());
            *gen_guard = gen_guard.wrapping_add(1);
            let mut guard = VIEWER_HELPER.lock().unwrap_or_else(|e| e.into_inner());
            guard.take()
        };
        if let Some(mut handle) = taken {
            if let Some(mut stdin) = handle.stdin.take() {
                let _ = write_helper_cmd(&mut stdin, &HelperInCmd::Stop);
                drop(stdin);
            }
            let _ = handle.child.kill();
            let _ = handle.child.wait();
            drop(handle._job);
        }
    }

    fn spawn_viewer_helper(hwnd: isize) {
        stop_viewer_helper();
        let exe_path = match crate::screen_supervisor::find_sidecar_executable() {
            Ok(p) => p,
            Err(e) => {
                dispatch_viewer_action(ViewerHookAction::Status(format!(
                    "viewer_hook_helper: executable missing: {e}"
                )));
                return;
            }
        };

        let parent_pid = std::process::id();
        let mut cmd = Command::new(&exe_path);
        cmd.arg("--viewer-kbd-hook")
            .arg("--parent-pid")
            .arg(parent_pid.to_string())
            .arg("--target-hwnd")
            .arg(format!("0x{:x}", hwnd as usize))
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null());
        {
            use std::os::windows::process::CommandExt;
            cmd.creation_flags(CREATE_NO_WINDOW);
        }

        let mut child = match cmd.spawn() {
            Ok(c) => c,
            Err(e) => {
                dispatch_viewer_action(ViewerHookAction::Status(format!(
                    "viewer_hook_helper: spawn FAILED {}: {e}",
                    exe_path.display()
                )));
                return;
            }
        };
        let pid = child.id();
        let job = match crate::screen_supervisor::WindowsJobGuard::create_kill_on_close() {
            Ok(j) => {
                if let Err(e) = j.assign_process(&child) {
                    dispatch_viewer_action(ViewerHookAction::Status(format!(
                        "viewer_hook_helper: job assign warning pid={pid}: {e}"
                    )));
                    None
                } else {
                    Some(j)
                }
            }
            Err(e) => {
                dispatch_viewer_action(ViewerHookAction::Status(format!(
                    "viewer_hook_helper: job create warning pid={pid}: {e}"
                )));
                None
            }
        };

        let stdin = child.stdin.take();
        let stdout = child.stdout.take();
        let my_gen = {
            let mut gen_guard = VIEWER_HELPER_GEN.lock().unwrap_or_else(|e| e.into_inner());
            *gen_guard = gen_guard.wrapping_add(1);
            *gen_guard
        };

        {
            let mut guard = VIEWER_HELPER.lock().unwrap_or_else(|e| e.into_inner());
            *guard = Some(ViewerHelperHandle {
                generation: my_gen,
                pid,
                stdin,
                child,
                _job: job,
            });
        }

        if let Some(stdout) = stdout {
            let _ = std::thread::Builder::new()
                .name("myserver-viewer-hook-stdout".to_string())
                .spawn(move || {
                    let reader = BufReader::new(stdout);
                    for line_res in reader.lines() {
                        let Ok(line) = line_res else {
                            break;
                        };
                        let trimmed = line.trim();
                        if trimmed.is_empty() {
                            continue;
                        }
                        if let Ok(msg) = serde_json::from_str::<HelperOutMsg>(trimmed) {
                            if let Some(action) = helper_msg_to_action(msg) {
                                dispatch_viewer_action(action);
                            }
                        }
                    }
                    let cleared = {
                        let mut guard = VIEWER_HELPER.lock().unwrap_or_else(|e| e.into_inner());
                        if let Some(cur) = guard.as_ref() {
                            if cur.generation == my_gen {
                                guard.take()
                            } else {
                                None
                            }
                        } else {
                            None
                        }
                    };
                    if let Some(mut stale) = cleared {
                        let _ = stale.child.wait();
                        dispatch_viewer_action(ViewerHookAction::Status(format!(
                            "viewer_hook_helper: exited pid={}",
                            stale.pid
                        )));
                    }
                });
        }

        dispatch_viewer_action(ViewerHookAction::Status(format!(
            "viewer_hook_helper: spawned pid={pid} target=0x{:x}",
            hwnd as usize
        )));
    }

    pub fn set_viewer_capture_target(hwnd: isize, window_label: String, enabled: bool) {
        if let Ok(mut guard) = VIEWER_CAPTURE_LABEL.lock() {
            *guard = window_label;
        }
        let active = enabled && hwnd != 0;
        if active {
            let updated_existing = {
                let mut guard = VIEWER_HELPER.lock().unwrap_or_else(|e| e.into_inner());
                if let Some(handle) = guard.as_mut() {
                    if let Some(stdin) = handle.stdin.as_mut() {
                        write_helper_cmd(stdin, &HelperInCmd::SetTarget { hwnd, active: true })
                    } else {
                        false
                    }
                } else {
                    false
                }
            };
            if !updated_existing {
                spawn_viewer_helper(hwnd);
            }
        } else {
            stop_viewer_helper();
        }
    }

    pub fn clear_viewer_capture_for_label(window_label: &str) {
        let should_clear = VIEWER_CAPTURE_LABEL
            .lock()
            .map(|g| *g == window_label)
            .unwrap_or(false);
        if should_clear {
            stop_viewer_helper();
        }
    }

    pub fn set_viewer_hook_handler<F>(mut on_event: F)
    where
        F: FnMut(ViewerHookEvent) + Send + 'static,
    {
        let (tx, rx) = mpsc::sync_channel::<ViewerHookAction>(128);
        if let Ok(mut guard) = VIEWER_HOOK_SENDER.lock() {
            *guard = Some(tx);
        }
        std::thread::Builder::new()
            .name("myserver-viewer-hook-worker".to_string())
            .spawn(move || {
                while let Ok(action) = rx.recv() {
                    let window_label = VIEWER_CAPTURE_LABEL
                        .lock()
                        .map(|g| g.clone())
                        .unwrap_or_default();
                    let label = if window_label.is_empty() {
                        "screen-viewer".to_string()
                    } else {
                        window_label
                    };
                    on_event(ViewerHookEvent {
                        window_label: label,
                        action,
                    });
                }
            })
            .ok();
    }

    fn is_explorer_class(hwnd: *mut c_void) -> bool {
        if hwnd.is_null() {
            return false;
        }
        let mut buf = [0u16; 64];
        let len = unsafe { GetClassNameW(hwnd, buf.as_mut_ptr(), buf.len() as i32) };
        if len <= 0 {
            return false;
        }
        let class_name = String::from_utf16_lossy(&buf[..len as usize]);
        class_name == "CabinetWClass" || class_name == "ExploreWClass"
    }

    unsafe extern "system" fn low_level_keyboard_proc(
        n_code: i32,
        w_param: usize,
        l_param: isize,
    ) -> isize {
        if n_code >= 0
            && HOOK_ENABLED.load(Ordering::Relaxed)
            && (w_param == WM_KEYDOWN || w_param == WM_SYSKEYDOWN)
            && l_param != 0
        {
            let kbd = unsafe { &*(l_param as *const KbdLlHookStruct) };
            let vk_code = kbd.vk_code;
            let action = match vk_code {
                VK_C => Some(ExplorerHotkeyAction::Copy),
                VK_V => Some(ExplorerHotkeyAction::Paste),
                _ => None,
            };

            if let Some(action) = action {
                let ctrl_down = unsafe { GetAsyncKeyState(VK_CONTROL) } < 0;
                let alt_down =
                    (kbd.flags & LLKHF_ALTDOWN) != 0 || unsafe { GetAsyncKeyState(VK_MENU) } < 0;
                let shift_up = unsafe { GetAsyncKeyState(VK_SHIFT) } >= 0;
                let lwin_up = unsafe { GetAsyncKeyState(VK_LWIN) } >= 0;
                let rwin_up = unsafe { GetAsyncKeyState(VK_RWIN) } >= 0;
                let rctrl_down = unsafe { GetAsyncKeyState(VK_RCONTROL) } < 0;
                let rmenu_down = unsafe { GetAsyncKeyState(VK_RMENU) } < 0;
                // On Windows AltGr layouts, AltGr synthesizes VK_LCONTROL + VK_RMENU, so !lctrl_down is always false.
                let altgr_only = rmenu_down && !rctrl_down;

                if ctrl_down && alt_down && shift_up && lwin_up && rwin_up && !altgr_only {
                    let fg = unsafe { GetForegroundWindow() };
                    if is_explorer_class(fg) {
                        let top_tab_hwnd = unsafe {
                            FindWindowExW(
                                fg,
                                core::ptr::null_mut(),
                                SHELL_TAB_WINDOW_CLASS_UTF16.as_ptr(),
                                core::ptr::null(),
                            )
                        };
                        if let Ok(guard) = HOOK_SENDER.try_lock() {
                            if let Some(tx) = guard.as_ref() {
                                let _ = tx.try_send(ExplorerHotkeyEvent {
                                    action,
                                    fg_hwnd: fg as isize,
                                    top_tab_hwnd: top_tab_hwnd as isize,
                                });
                            }
                        }
                        return 1;
                    }
                }
            }
        }

        unsafe { CallNextHookEx(core::ptr::null_mut(), n_code, w_param, l_param) }
    }

    pub fn start_explorer_hook<F>(on_event: F)
    where
        F: FnMut(ExplorerHotkeyEvent) + Send + 'static,
    {
        start_explorer_hook_with_logger(on_event, |_| {});
    }

    pub fn start_explorer_hook_with_logger<F, L>(mut on_event: F, on_log: L)
    where
        F: FnMut(ExplorerHotkeyEvent) + Send + 'static,
        L: Fn(&str) + Send + Sync + 'static,
    {
        let log_cb = std::sync::Arc::new(on_log);
        let (tx, rx) = mpsc::sync_channel::<ExplorerHotkeyEvent>(16);
        if let Ok(mut guard) = HOOK_SENDER.lock() {
            *guard = Some(tx);
        }

        std::thread::Builder::new()
            .name("myserver-explorer-hook-worker".to_string())
            .spawn(move || {
                while let Ok(ev) = rx.recv() {
                    on_event(ev);
                }
            })
            .ok();

        let log_hook = log_cb.clone();
        std::thread::Builder::new()
            .name("myserver-explorer-ll-hook".to_string())
            .spawn(move || {
                let tid = unsafe { GetCurrentThreadId() };
                HOOK_THREAD_ID.store(tid, Ordering::SeqCst);

                let hmod = unsafe { GetModuleHandleW(core::ptr::null()) };
                let hook = unsafe {
                    SetWindowsHookExW(WH_KEYBOARD_LL, low_level_keyboard_proc, hmod, 0)
                };
                if hook.is_null() {
                    let err = unsafe { GetLastError() };
                    log_hook(&format!(
                        "explorer_hook: SetWindowsHookExW FAILED GetLastError={} hmod={:?} tid={}",
                        err, hmod, tid
                    ));
                    HOOK_THREAD_ID.store(0, Ordering::SeqCst);
                    if let Ok(mut guard) = HOOK_SENDER.lock() {
                        *guard = None;
                    }
                    return;
                }
                log_hook(&format!(
                    "explorer_hook: SetWindowsHookExW installed ok hook={:?} tid={}",
                    hook, tid
                ));

                let mut msg = Msg {
                    hwnd: core::ptr::null_mut(),
                    message: 0,
                    w_param: 0,
                    l_param: 0,
                    time: 0,
                    pt: Point { x: 0, y: 0 },
                    l_private: 0,
                };
                let mut loop_ret;
                loop {
                    loop_ret = unsafe { GetMessageW(&mut msg, core::ptr::null_mut(), 0, 0) };
                    if loop_ret <= 0 {
                        break;
                    }
                    unsafe {
                        TranslateMessage(&msg);
                        DispatchMessageW(&msg);
                    }
                }
                log_hook(&format!(
                    "explorer_hook: message loop exited ret={} tid={}",
                    loop_ret, tid
                ));

                unsafe {
                    UnhookWindowsHookEx(hook);
                }
                HOOK_THREAD_ID.store(0, Ordering::SeqCst);
                if let Ok(mut guard) = HOOK_SENDER.lock() {
                    *guard = None;
                }
            })
            .ok();
    }

    pub fn stop_explorer_hook() {
        stop_viewer_helper();
        if let Ok(mut guard) = VIEWER_HOOK_SENDER.lock() {
            *guard = None;
        }
        let tid = HOOK_THREAD_ID.load(Ordering::SeqCst);
        if tid != 0 {
            unsafe {
                PostThreadMessageW(tid, WM_QUIT, 0, 0);
            }
        }
    }
}

#[cfg(not(target_os = "windows"))]
mod imp {
    use super::{ExplorerHotkeyEvent, ViewerHookEvent};

    pub fn start_explorer_hook<F>(_on_event: F)
    where
        F: FnMut(ExplorerHotkeyEvent) + Send + 'static,
    {
    }

    pub fn start_explorer_hook_with_logger<F, L>(_on_event: F, _on_log: L)
    where
        F: FnMut(ExplorerHotkeyEvent) + Send + 'static,
        L: Fn(&str) + Send + Sync + 'static,
    {
    }

    pub fn stop_explorer_hook() {}

    pub fn set_viewer_capture_target(_hwnd: isize, _window_label: String, _enabled: bool) {}

    pub fn clear_viewer_capture_for_label(_window_label: &str) {}

    pub fn foreground_window_hwnd() -> isize {
        0
    }

    pub fn describe_hwnd(hwnd_val: isize) -> String {
        format!("0x{:x}", hwnd_val as usize)
    }

    pub fn set_viewer_hook_handler<F>(_on_event: F)
    where
        F: FnMut(ViewerHookEvent) + Send + 'static,
    {
    }

    pub fn run_viewer_hook_helper_cli<I>(_args: I) -> Result<(), String>
    where
        I: IntoIterator<Item = String>,
    {
        Err("--viewer-kbd-hook hanya didukung di Windows.".to_string())
    }
}

pub use imp::{
    clear_viewer_capture_for_label, describe_hwnd, foreground_window_hwnd,
    run_viewer_hook_helper_cli, set_viewer_capture_target, set_viewer_hook_handler,
    start_explorer_hook, start_explorer_hook_with_logger, stop_explorer_hook,
};
