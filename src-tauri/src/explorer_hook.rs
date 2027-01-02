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
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ViewerHookAction {
    ShortcutQuit,
    ShortcutToggleLock,
    ShortcutToggleFullscreen,
    ShortcutToggleHud,
    KeyScancode {
        scancode: u16,
        pressed: bool,
        extended: bool,
    },
    Diag {
        vk_code: u32,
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
    use std::ffi::c_void;
    use std::sync::atomic::{AtomicBool, AtomicIsize, AtomicU32, AtomicU8, Ordering};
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
    const VIEWER_DIAG_MAX_EVENTS: u32 = 30;

    const BIT_LWIN: u8 = 1u8 << 0;
    const BIT_RWIN: u8 = 1u8 << 1;
    const BIT_TAB: u8 = 1u8 << 2;
    const BIT_F4: u8 = 1u8 << 3;
    const BIT_ESC: u8 = 1u8 << 4;
    const BIT_SPACE: u8 = 1u8 << 5;
    const BIT_PRINTSCREEN: u8 = 1u8 << 6;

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
    struct Point {
        x: i32,
        y: i32,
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
    }

    #[allow(non_snake_case)]
    #[link(name = "kernel32")]
    unsafe extern "system" {
        fn GetModuleHandleW(lpModuleName: *const u16) -> *mut c_void;
        fn GetCurrentThreadId() -> u32;
        fn GetCurrentThread() -> *mut c_void;
        fn SetThreadPriority(hThread: *mut c_void, nPriority: i32) -> i32;
        fn GetLastError() -> u32;
    }

    static HOOK_THREAD_ID: AtomicU32 = AtomicU32::new(0);
    static HOOK_SENDER: Mutex<Option<mpsc::SyncSender<ExplorerHotkeyEvent>>> = Mutex::new(None);
    static VIEWER_HOOK_THREAD_ID: AtomicU32 = AtomicU32::new(0);
    static VIEWER_CAPTURE_ACTIVE: AtomicBool = AtomicBool::new(false);
    static VIEWER_CAPTURE_HWND: AtomicIsize = AtomicIsize::new(0);
    static VIEWER_HELD_MASK: AtomicU8 = AtomicU8::new(0);
    static VIEWER_MOD_MASK: AtomicU8 = AtomicU8::new(0);
    static VIEWER_FIRST_KEY_LOGGED: AtomicBool = AtomicBool::new(false);
    static VIEWER_DIAG_BUDGET: AtomicU32 = AtomicU32::new(0);
    static VIEWER_CAPTURE_LABEL: Mutex<String> = Mutex::new(String::new());
    static VIEWER_HOOK_SENDER: Mutex<Option<mpsc::SyncSender<ViewerHookAction>>> = Mutex::new(None);

    fn emit_viewer_action(action: ViewerHookAction) {
        if let Ok(guard) = VIEWER_HOOK_SENDER.try_lock() {
            if let Some(tx) = guard.as_ref() {
                let _ = tx.try_send(action);
            }
        }
    }

    fn maybe_emit_viewer_diag(
        vk_code: u32,
        w_param: usize,
        flags: u32,
        fg_hwnd: isize,
        target_hwnd: isize,
        matched_fg: bool,
        blocked: bool,
    ) {
        let had_budget = VIEWER_DIAG_BUDGET
            .fetch_update(Ordering::Relaxed, Ordering::Relaxed, |v| v.checked_sub(1))
            .is_ok();
        if had_budget {
            emit_viewer_action(ViewerHookAction::Diag {
                vk_code,
                w_param,
                flags,
                fg_hwnd,
                target_hwnd,
                matched_fg,
                blocked,
            });
        }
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
        format!("0x{:x}(class={},pid={})", hwnd_val as usize, class_name, pid)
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

    fn map_viewer_system_key(vk_code: u32) -> Option<(u8, u16, bool, bool)> {
        if vk_code == VK_LWIN as u32 {
            Some((BIT_LWIN, 0x5B, true, false))
        } else if vk_code == VK_RWIN as u32 {
            Some((BIT_RWIN, 0x5C, true, false))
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

    fn stop_viewer_hook_thread() {
        let tid = VIEWER_HOOK_THREAD_ID.swap(0, Ordering::SeqCst);
        if tid != 0 {
            unsafe {
                PostThreadMessageW(tid, WM_QUIT, 0, 0);
            }
        }
    }

    fn update_viewer_mod_mask(vk_code: u32, is_down: bool, is_up: bool) -> u8 {
        let bit = if vk_code == VK_LCONTROL as u32 {
            MOD_LCTRL
        } else if vk_code == VK_RCONTROL as u32 {
            MOD_RCTRL
        } else if vk_code == VK_CONTROL as u32 {
            MOD_LCTRL
        } else if vk_code == VK_LMENU as u32 {
            MOD_LALT
        } else if vk_code == VK_RMENU as u32 {
            MOD_RALT
        } else if vk_code == VK_MENU as u32 {
            MOD_LALT
        } else if vk_code == VK_LSHIFT as u32 {
            MOD_LSHIFT
        } else if vk_code == VK_RSHIFT as u32 {
            MOD_RSHIFT
        } else if vk_code == VK_SHIFT as u32 {
            MOD_LSHIFT
        } else {
            0
        };
        if bit != 0 {
            if is_down {
                return VIEWER_MOD_MASK.fetch_or(bit, Ordering::Relaxed) | bit;
            } else if is_up {
                return VIEWER_MOD_MASK.fetch_and(!bit, Ordering::Relaxed) & !bit;
            }
        }
        VIEWER_MOD_MASK.load(Ordering::Relaxed)
    }

    unsafe extern "system" fn viewer_low_level_keyboard_proc(
        n_code: i32,
        w_param: usize,
        l_param: isize,
    ) -> isize {
        if n_code < 0 || l_param == 0 || !VIEWER_CAPTURE_ACTIVE.load(Ordering::Relaxed) {
            return unsafe { CallNextHookEx(core::ptr::null_mut(), n_code, w_param, l_param) };
        }
        let kbd = unsafe { &*(l_param as *const KbdLlHookStruct) };
        let target_hwnd = VIEWER_CAPTURE_HWND.load(Ordering::Relaxed);
        let fg = unsafe { GetForegroundWindow() };
        let fg_val = fg as isize;
        let matched_fg = is_target_foreground(fg, target_hwnd);
        let is_down = w_param == WM_KEYDOWN || w_param == WM_SYSKEYDOWN;
        let is_up = w_param == WM_KEYUP || w_param == WM_SYSKEYUP;

        let mod_mask = update_viewer_mod_mask(kbd.vk_code, is_down, is_up);

        if is_down && !VIEWER_FIRST_KEY_LOGGED.swap(true, Ordering::Relaxed) {
            emit_viewer_action(ViewerHookAction::Diag {
                vk_code: kbd.vk_code,
                w_param,
                flags: kbd.flags,
                fg_hwnd: fg_val,
                target_hwnd,
                matched_fg,
                blocked: false,
            });
        }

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

            if is_down && ctrl_down && alt_down && shift_down && kbd.vk_code == VK_Q {
                VIEWER_CAPTURE_ACTIVE.store(false, Ordering::SeqCst);
                VIEWER_HELD_MASK.store(0, Ordering::SeqCst);
                VIEWER_MOD_MASK.store(0, Ordering::SeqCst);
                maybe_emit_viewer_diag(
                    kbd.vk_code,
                    w_param,
                    kbd.flags,
                    fg_val,
                    target_hwnd,
                    true,
                    true,
                );
                emit_viewer_action(ViewerHookAction::ShortcutQuit);
                return 1;
            }

            if let Some((bit, scancode, extended, requires_alt)) =
                map_viewer_system_key(kbd.vk_code)
            {
                if is_down {
                    if !requires_alt || alt_down {
                        VIEWER_HELD_MASK.fetch_or(bit, Ordering::SeqCst);
                        maybe_emit_viewer_diag(
                            kbd.vk_code,
                            w_param,
                            kbd.flags,
                            fg_val,
                            target_hwnd,
                            true,
                            true,
                        );
                        emit_viewer_action(ViewerHookAction::KeyScancode {
                            scancode,
                            pressed: true,
                            extended,
                        });
                        return 1;
                    }
                } else if is_up {
                    if (VIEWER_HELD_MASK.fetch_and(!bit, Ordering::SeqCst) & bit) != 0 {
                        emit_viewer_action(ViewerHookAction::KeyScancode {
                            scancode,
                            pressed: false,
                            extended,
                        });
                        return 1;
                    }
                }
            }
        } else {
            VIEWER_HELD_MASK.store(0, Ordering::Relaxed);
            VIEWER_MOD_MASK.store(0, Ordering::Relaxed);
            if is_down && target_hwnd != 0 && map_viewer_system_key(kbd.vk_code).is_some() {
                maybe_emit_viewer_diag(
                    kbd.vk_code,
                    w_param,
                    kbd.flags,
                    fg_val,
                    target_hwnd,
                    false,
                    false,
                );
            }
        }

        unsafe { CallNextHookEx(core::ptr::null_mut(), n_code, w_param, l_param) }
    }

    fn start_viewer_hook_thread() {
        stop_viewer_hook_thread();
        std::thread::Builder::new()
            .name("myserver-viewer-ll-hook".to_string())
            .spawn(move || {
                let tid = unsafe { GetCurrentThreadId() };
                VIEWER_HOOK_THREAD_ID.store(tid, Ordering::SeqCst);
                let _ = unsafe { SetThreadPriority(GetCurrentThread(), THREAD_PRIORITY_TIME_CRITICAL) };

                // Force creation of the thread message queue before installing WH_KEYBOARD_LL.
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

                let mut hook = unsafe {
                    SetWindowsHookExW(
                        WH_KEYBOARD_LL,
                        viewer_low_level_keyboard_proc,
                        core::ptr::null_mut(),
                        0,
                    )
                };
                if hook.is_null() {
                    let hmod = unsafe { GetModuleHandleW(core::ptr::null()) };
                    hook = unsafe {
                        SetWindowsHookExW(WH_KEYBOARD_LL, viewer_low_level_keyboard_proc, hmod, 0)
                    };
                }
                if hook.is_null() {
                    let err = unsafe { GetLastError() };
                    emit_viewer_action(ViewerHookAction::Status(format!(
                        "viewer_hook: SetWindowsHookExW FAILED err={} tid={}",
                        err, tid
                    )));
                    let _ = VIEWER_HOOK_THREAD_ID.compare_exchange(
                        tid,
                        0,
                        Ordering::SeqCst,
                        Ordering::SeqCst,
                    );
                    return;
                }
                emit_viewer_action(ViewerHookAction::Status(format!(
                    "viewer_hook: SetWindowsHookExW installed ok hook={:?} tid={}",
                    hook, tid
                )));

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
                let _ = VIEWER_HOOK_THREAD_ID.compare_exchange(
                    tid,
                    0,
                    Ordering::SeqCst,
                    Ordering::SeqCst,
                );
                emit_viewer_action(ViewerHookAction::Status(format!(
                    "viewer_hook: unhooked ret={} tid={}",
                    loop_ret, tid
                )));
            })
            .ok();
    }

    pub fn set_viewer_capture_target(hwnd: isize, window_label: String, enabled: bool) {
        if let Ok(mut guard) = VIEWER_CAPTURE_LABEL.lock() {
            *guard = window_label;
        }
        let active = enabled && hwnd != 0;
        let was_active = VIEWER_CAPTURE_ACTIVE.load(Ordering::SeqCst);
        VIEWER_CAPTURE_HWND.store(hwnd, Ordering::SeqCst);
        VIEWER_CAPTURE_ACTIVE.store(active, Ordering::SeqCst);
        if active {
            if !was_active || VIEWER_HOOK_THREAD_ID.load(Ordering::SeqCst) == 0 {
                VIEWER_DIAG_BUDGET.store(VIEWER_DIAG_MAX_EVENTS, Ordering::Relaxed);
                VIEWER_FIRST_KEY_LOGGED.store(false, Ordering::Relaxed);
                VIEWER_HELD_MASK.store(0, Ordering::SeqCst);
                VIEWER_MOD_MASK.store(0, Ordering::SeqCst);
                start_viewer_hook_thread();
            }
        } else {
            VIEWER_DIAG_BUDGET.store(0, Ordering::Relaxed);
            VIEWER_HELD_MASK.store(0, Ordering::SeqCst);
            VIEWER_MOD_MASK.store(0, Ordering::SeqCst);
            stop_viewer_hook_thread();
        }
    }

    pub fn clear_viewer_capture_for_label(window_label: &str) {
        if let Ok(guard) = VIEWER_CAPTURE_LABEL.lock() {
            if *guard == window_label {
                VIEWER_CAPTURE_ACTIVE.store(false, Ordering::SeqCst);
                VIEWER_CAPTURE_HWND.store(0, Ordering::SeqCst);
                VIEWER_DIAG_BUDGET.store(0, Ordering::Relaxed);
                VIEWER_HELD_MASK.store(0, Ordering::SeqCst);
                VIEWER_MOD_MASK.store(0, Ordering::SeqCst);
                stop_viewer_hook_thread();
            }
        }
    }

    pub fn set_viewer_hook_handler<F>(mut on_event: F)
    where
        F: FnMut(ViewerHookEvent) + Send + 'static,
    {
        let (tx, rx) = mpsc::sync_channel::<ViewerHookAction>(64);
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
        VIEWER_CAPTURE_ACTIVE.store(false, Ordering::SeqCst);
        VIEWER_CAPTURE_HWND.store(0, Ordering::SeqCst);
        VIEWER_DIAG_BUDGET.store(0, Ordering::Relaxed);
        VIEWER_HELD_MASK.store(0, Ordering::SeqCst);
        VIEWER_MOD_MASK.store(0, Ordering::SeqCst);
        stop_viewer_hook_thread();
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

    pub fn describe_hwnd(hwnd_val: isize) -> String {
        format!("0x{:x}", hwnd_val as usize)
    }

    pub fn set_viewer_hook_handler<F>(_on_event: F)
    where
        F: FnMut(ViewerHookEvent) + Send + 'static,
    {
    }
}

pub use imp::{
    clear_viewer_capture_for_label, describe_hwnd, set_viewer_capture_target,
    set_viewer_hook_handler, start_explorer_hook, start_explorer_hook_with_logger,
    stop_explorer_hook,
};
